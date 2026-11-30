"""Cache entries, the stores and the lookup/store logic, without a server."""

import asyncio
import dataclasses
import time
import uuid
from decimal import Decimal
from typing import Any

import pytest

from switchboard.cache import CacheStatus, ResponseCache, answer_to_cache, parse_cache_control
from switchboard.cache.entry import CachedAnswer, EntryError
from switchboard.cache.exact import CacheUnavailableError, MemoryExactStore
from switchboard.cache.semantic import MemorySemanticStore, SemanticQuery
from switchboard.routing import parse_routing_config
from switchboard.routing.config import CachePolicy, ExactCachePolicy, ModelKind
from switchboard.routing.table import RoutePlan, RouteRequest, RoutingTable
from switchboard.schemas.chat import ChatRequest
from switchboard.schemas.encode import Aggregator
from switchboard.schemas.events import (
    Finish,
    FinishReason,
    MessageStart,
    RefusalDelta,
    StreamEvent,
    TextDelta,
    ToolCallArgsDelta,
    ToolCallStart,
    Usage,
)
from tests.support import key_context

CONFIG = """\
version: 1
providers:
  fake: { type: openai, base_url: "http://fake:8000/v1" }
models:
  fake/chat: { upstream_model: chat }
  fake/embed: { upstream_model: embed, kind: embedding }
aliases:
  exact:
    targets: [{ model: fake/chat }]
    cache: { exact: { ttl: 1m } }
  semantic:
    targets: [{ model: fake/chat }]
    cache: { semantic: { embedding: embed, threshold: 0.9 } }
  both:
    targets: [{ model: fake/chat }]
    cache: { exact: {}, semantic: { embedding: embed } }
  keyed:
    targets: [{ model: fake/chat }]
    cache: { scope: key, exact: {} }
  plain:
    targets: [{ model: fake/chat }]
  embed:
    targets: [{ model: fake/embed }]
"""
POLICY = CachePolicy(exact=ExactCachePolicy())
TABLE = RoutingTable(parse_routing_config(CONFIG, env={}))


def plan(alias: str) -> RoutePlan:
    return TABLE.plan(RouteRequest(model=alias, kind=ModelKind.CHAT, chat=request()))


def request(text: str = "hello", **fields: Any) -> ChatRequest:
    return ChatRequest.model_validate(
        {"model": "x", "messages": [{"role": "user", "content": text}], **fields}
    )


def answer(text: str = "hi there", cost: str = "0.01") -> CachedAnswer:
    return CachedAnswer(
        model="fake/chat",
        served_model="chat-2026",
        text=text,
        tool_calls=(),
        finish_reason=FinishReason.STOP,
        usage=Usage(input=10, output=3),
        cost_usd=Decimal(cost),
        created_at=time.time(),
    )


def aggregate(*events: StreamEvent) -> Aggregator:
    aggregator = Aggregator(completion_id="c", created=0, model="chat")
    for event in events:
        aggregator.add(event)
    return aggregator


# --- entries -----------------------------------------------------------------------------


def test_entry_round_trips_and_replays_like_the_original() -> None:
    original = aggregate(
        MessageStart(None, "chat-2026"),
        TextDelta("Hello "),
        TextDelta("world"),
        ToolCallStart(0, "call_1", "weather"),
        ToolCallArgsDelta(0, '{"city":'),
        ToolCallArgsDelta(0, '"Paris"}'),
        Finish(FinishReason.TOOL_CALLS),
        Usage(input=5, cache_read=2, output=7, reasoning=1),
    )
    policy = CachePolicy(exact=ExactCachePolicy(), cache_tool_calls=True)
    entry = answer_to_cache(original, model="fake/chat", cost_usd=Decimal("0.5"), policy=policy)
    assert entry is not None
    restored = CachedAnswer.from_bytes(entry.to_bytes())
    assert restored == entry
    replayed = aggregate(*restored.events())
    assert replayed.result()["choices"] == original.result()["choices"]
    assert replayed.result()["usage"] == original.result()["usage"]
    assert replayed.model == "chat-2026"


@pytest.mark.parametrize(
    ("events", "cache_tool_calls", "cached"),
    [
        ([TextDelta("x"), Finish(FinishReason.STOP)], False, True),
        ([TextDelta("x"), Finish(FinishReason.LENGTH)], False, False),
        ([TextDelta("x"), Finish(FinishReason.CONTENT_FILTER)], False, False),
        ([RefusalDelta("no"), Finish(FinishReason.STOP)], False, False),
        ([TextDelta("x")], False, False),  # never finished
        ([Finish(FinishReason.STOP)], False, False),  # empty
        ([ToolCallStart(0, "c", "f"), Finish(FinishReason.TOOL_CALLS)], False, False),
        ([ToolCallStart(0, "c", "f"), Finish(FinishReason.TOOL_CALLS)], True, True),
    ],
)
def test_only_complete_answers_are_cached(
    events: list[StreamEvent], cache_tool_calls: bool, cached: bool
) -> None:
    policy = CachePolicy(exact=ExactCachePolicy(), cache_tool_calls=cache_tool_calls)
    entry = answer_to_cache(aggregate(*events), model="m", cost_usd=Decimal(0), policy=policy)
    assert (entry is not None) is cached


@pytest.mark.parametrize("data", [b"", b"not zstd", answer().to_bytes()[:-3]])
def test_corrupt_entries_are_rejected(data: bytes) -> None:
    with pytest.raises(EntryError):
        CachedAnswer.from_bytes(data)


# --- stores ------------------------------------------------------------------------------


async def test_memory_exact_store_expires_and_evicts() -> None:
    store = MemoryExactStore(max_entries=2)
    await store.set("a", b"1", ttl=60)
    await store.set("b", b"2", ttl=0.01)
    await asyncio.sleep(0.02)
    assert await store.get("b") is None
    await store.set("c", b"3", ttl=60)
    await store.set("d", b"4", ttl=60)
    assert await store.get("a") is None  # least recently used
    assert await store.get("d") == b"4"


async def test_memory_semantic_store_matches_by_context_and_threshold() -> None:
    store = MemorySemanticStore(dimensions=2)
    query = SemanticQuery("t:a", b"ctx", [1.0, 0.0], threshold=0.95)
    await store.add(query, target="m", value=b"v", cost=Decimal(0), ttl=60)
    close = SemanticQuery("t:a", b"ctx", [0.99, 0.141], threshold=0.95)
    hit, similarity = await store.find(close)
    assert hit is not None
    assert hit.value == b"v"
    assert similarity == pytest.approx(0.99, abs=0.001)
    far = SemanticQuery("t:a", b"ctx", [0.8, 0.6], threshold=0.95)
    missed, best = await store.find(far)
    assert missed is None
    assert best == pytest.approx(0.8)
    assert (await store.find(SemanticQuery("t:b", b"ctx", [1.0, 0.0], 0.95)))[0] is None
    assert (await store.find(SemanticQuery("t:a", b"other", [1.0, 0.0], 0.95)))[0] is None
    aged = SemanticQuery("t:a", b"ctx", [1.0, 0.0], 0.95, max_age=0)
    await asyncio.sleep(0.01)
    assert (await store.find(aged))[0] is None


# --- lookups -----------------------------------------------------------------------------


class Embeddings:
    """Embeds "@<x>,<y>" as that vector; anything else fails."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, model: str, text: str) -> list[float]:
        self.calls.append((model, text))
        if not text.startswith("@"):
            raise CacheUnavailableError("no embedding")
        x, y = text[1:].split(",")
        return [float(x), float(y)]


class BrokenExact(MemoryExactStore):
    async def get(self, key: str) -> bytes | None:
        raise CacheUnavailableError("redis down")


KEY = key_context()


def cache(exact: MemoryExactStore | None = None) -> ResponseCache:
    return ResponseCache(exact or MemoryExactStore(), MemorySemanticStore(dimensions=2))


async def lookup(
    service: ResponseCache, alias: str, chat: ChatRequest, header: str | None = None, **kw: Any
) -> Any:
    embed = kw.pop("embed", Embeddings())
    key = kw.pop("key", KEY)
    return await service.lookup(chat, plan(alias), key, parse_cache_control(header), embed)


async def settle(service: ResponseCache) -> None:
    await service.aclose()


async def test_plain_routes_are_disabled() -> None:
    result = await lookup(cache(), "plain", request())
    assert result.status is CacheStatus.DISABLED
    assert not result.wants_answer
    assert result.status.header is None


async def test_exact_miss_store_hit() -> None:
    service = cache()
    first = await lookup(service, "exact", request())
    assert first.status is CacheStatus.MISS
    assert first.wants_answer
    first.store(answer())
    await settle(service)
    second = await lookup(service, "exact", request(stream=True))
    assert second.status is CacheStatus.EXACT_HIT
    assert second.hit is not None
    assert second.hit.text == "hi there"
    assert second.status.header == "HIT"
    assert second.status.label == "hit"


async def test_no_cache_skips_the_read_but_writes() -> None:
    service = cache()
    (await lookup(service, "exact", request())).store(answer("old"))
    await settle(service)
    fresh = await lookup(service, "exact", request(), "no-cache")
    assert fresh.status is CacheStatus.BYPASS
    assert fresh.hit is None
    assert fresh.wants_answer
    fresh.store(answer("new"))
    await settle(service)
    hit = await lookup(service, "exact", request())
    assert hit.hit is not None
    assert hit.hit.text == "new"


async def test_no_store_neither_reads_nor_writes() -> None:
    service = cache()
    (await lookup(service, "exact", request())).store(answer())
    await settle(service)
    result = await lookup(service, "exact", request(), "no-store")
    assert result.status is CacheStatus.BYPASS
    assert result.hit is None
    assert not result.wants_answer


async def test_max_age_rejects_older_entries() -> None:
    service = cache()
    old = dataclasses.replace(answer(), created_at=time.time() - 120)
    (await lookup(service, "exact", request())).store(old)
    await settle(service)
    assert (await lookup(service, "exact", request(), "max-age=60")).hit is None
    assert (await lookup(service, "exact", request(), "max-age=600")).hit is not None


async def test_key_scope_keeps_keys_apart_and_team_scope_shares() -> None:
    service = cache()
    other_key = key_context("sb_live_" + "U" * 43)  # same team, another key
    other_team = key_context("sb_live_" + "V" * 43, team_id=uuid.uuid4())
    for alias in ("exact", "keyed"):
        (await lookup(service, alias, request())).store(answer())
    await settle(service)
    assert (await lookup(service, "exact", request(), key=other_key)).hit is not None
    assert (await lookup(service, "exact", request(), key=other_team)).hit is None
    assert (await lookup(service, "keyed", request(), key=other_key)).hit is None
    assert (await lookup(service, "keyed", request())).hit is not None


async def test_unavailable_store_is_a_bypass_not_an_error() -> None:
    result = await lookup(cache(BrokenExact()), "exact", request())
    assert result.status is CacheStatus.BYPASS
    assert result.wants_answer  # writes still try (and fail quietly)


async def test_semantic_hit_above_threshold_and_miss_below() -> None:
    service = cache()
    first = await lookup(service, "semantic", request("@1,0"))
    assert first.status is CacheStatus.MISS
    assert first.semantic is not None
    first.store(answer())
    await settle(service)
    near = await lookup(service, "semantic", request("@0.95,0.31"))  # cos ≈ 0.95
    assert near.status is CacheStatus.SEMANTIC_HIT
    assert near.similarity == pytest.approx(0.95, abs=0.01)
    assert near.status.header == "SEMANTIC_HIT"
    far = await lookup(service, "semantic", request("@0.8,0.6"))  # cos = 0.8
    assert far.status is CacheStatus.MISS


async def test_semantic_needs_the_same_context() -> None:
    service = cache()
    (await lookup(service, "semantic", request("@1,0"))).store(answer())
    await settle(service)
    other = request("@1,0", temperature=0.1)
    assert (await lookup(service, "semantic", other)).hit is None
    system = ChatRequest.model_validate(
        {
            "model": "x",
            "messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "@1,0"}],
        }
    )
    assert (await lookup(service, "semantic", system)).hit is None


async def test_semantic_is_skipped_for_non_text_final_turns() -> None:
    embed = Embeddings()
    image = ChatRequest.model_validate(
        {
            "model": "x",
            "messages": [
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "u"}}]}
            ],
        }
    )
    result = await lookup(cache(), "semantic", image, embed=embed)
    assert embed.calls == []
    assert result.status is CacheStatus.BYPASS  # no tier could be read
    assert result.semantic is None


async def test_failed_embedding_is_a_miss_for_the_exact_tier_only() -> None:
    result = await lookup(cache(), "both", request("no vector"))
    assert result.status is CacheStatus.MISS  # the exact tier was read
    assert result.semantic is None
    assert result.exact_key is not None


async def test_wrong_embedding_size_is_an_error() -> None:
    service = ResponseCache(MemoryExactStore(), MemorySemanticStore(dimensions=3))
    result = await lookup(service, "semantic", request("@1,0"))
    assert result.status is CacheStatus.BYPASS
    assert result.semantic is None


async def test_semantic_embeds_once_for_lookup_and_store() -> None:
    embed = Embeddings()
    service = cache()
    result = await lookup(service, "semantic", request("@1,0"), embed=embed)
    result.store(answer())
    await settle(service)
    assert embed.calls == [("embed", "@1,0")]


async def test_slow_embedding_times_out_as_a_miss() -> None:
    async def slow(model: str, text: str) -> list[float]:
        await asyncio.sleep(10)
        return [1.0, 0.0]

    config = CONFIG.replace(
        "cache: { semantic: { embedding: embed, threshold: 0.9 } }",
        "cache: { semantic: { embedding: embed, threshold: 0.9, lookup_timeout: 50ms } }",
    )
    table = RoutingTable(parse_routing_config(config, env={}))
    route = table.plan(RouteRequest(model="semantic", kind=ModelKind.CHAT, chat=request()))
    started = time.perf_counter()
    result = await cache().lookup(request("@1,0"), route, KEY, parse_cache_control(None), slow)
    assert time.perf_counter() - started < 1
    assert result.status is CacheStatus.BYPASS
