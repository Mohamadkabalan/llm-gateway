"""Phase 5 acceptance on real sockets: the exact cache (fakeredis) and the semantic
cache (the in-memory store, crafted fake embeddings), driven through the gateway.

Upstream calls are counted in the fake provider's stats, so "a hit reaches no
upstream" is checked directly. Writes happen in the background after the response,
so tests wait for the write counter before the request that should hit.
"""

import asyncio
import socket
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import fakeredis
import pytest
from prometheus_client import REGISTRY

from switchboard.storage.clients import create_redis
from tests.component.conftest import API_KEY, Stack, StackFactory
from tests.support import key_context, key_store

FAST = {"ttft_ms": 0, "interval_ms": 0, "chunks": 4}
CHAT = "/v1/chat/completions"
ALIASES = """\
  cached:
    targets: [{ model: fake/fake-chat }]
    cache: { exact: { ttl: 1m } }
  cached-tools:
    targets: [{ model: fake/fake-chat }]
    cache: { exact: { ttl: 1m }, cache_tool_calls: true }
  per-key:
    targets: [{ model: fake/fake-chat }]
    cache: { scope: key, exact: { ttl: 1m } }
  semantic:
    targets: [{ model: fake/fake-chat }]
    cache:
      exact: { ttl: 1m }
      semantic: { embedding: embed, threshold: 0.95, ttl: 1m }
"""
OTHER_KEY = "sb_live_" + "O" * 43  # same team as API_KEY
OTHER_TEAM_KEY = "sb_live_" + "X" * 43


def body(model: str = "cached", text: str = "hello", **extra: Any) -> dict[str, Any]:
    return {
        "model": model,
        "messages": [{"role": "user", "content": text}],
        "fake": {**FAST, **extra.pop("fake", {})},
        **extra,
    }


def writes(tier: str) -> float:
    labels = {"tier": tier, "result": "stored"}
    return REGISTRY.get_sample_value("switchboard_cache_writes_total", labels) or 0.0


async def until_written(tier: str, before: float) -> None:
    async with asyncio.timeout(2):
        while writes(tier) <= before:  # noqa: ASYNC110 (a metric has no event to wait on)
            await asyncio.sleep(0.005)


def upstream(stack: Stack) -> int:
    return stack.fake.stats.requests[CHAT]


@pytest.fixture
async def cached(make_stack: StackFactory) -> AsyncIterator[Stack]:
    keys = key_store(
        (API_KEY, key_context()),
        (OTHER_KEY, key_context(OTHER_KEY, key_name="other")),
        (OTHER_TEAM_KEY, key_context(OTHER_TEAM_KEY, team_id=uuid.uuid4(), team_name="b")),
    )
    async with make_stack(
        aliases=ALIASES,
        keys=keys,
        priced=True,
        redis=fakeredis.FakeAsyncRedis(),
        semantic_cache_dimensions=8,
    ) as stack:
        yield stack


async def test_miss_then_hit_non_streaming(cached: Stack) -> None:
    async with cached.http() as http:
        before = writes("exact")
        first = await http.post(CHAT, json=body())
        assert first.status_code == 200
        assert first.headers["x-switchboard-cache"] == "MISS"
        assert "age" not in first.headers
        await until_written("exact", before)

        second = await http.post(CHAT, json=body())
    assert second.status_code == 200
    assert second.headers["x-switchboard-cache"] == "HIT"
    assert int(second.headers["age"]) >= 0
    assert second.headers["x-switchboard-model"] == "fake/fake-chat"
    assert second.headers["x-switchboard-attempts"] == "0"
    assert upstream(cached) == 1  # the hit never reached the provider
    a, b = first.json(), second.json()
    assert b["choices"] == a["choices"]
    assert b["usage"] == a["usage"]
    assert b["model"] == a["model"]
    assert b["id"] != a["id"]

    miss, hit = cached.usage.events
    assert (miss.cache_status, hit.cache_status) == ("miss", "exact_hit")
    assert miss.cost_usd > 0
    assert hit.cost_usd == 0
    assert hit.saved_usd == miss.cost_usd
    assert hit.input_tokens is None
    assert hit.model == "fake/fake-chat"


async def test_streaming_miss_and_hit_replay_the_same_answer(cached: Stack) -> None:
    sdk = cached.sdk()
    request: dict[str, Any] = {
        "model": "cached",
        "messages": [{"role": "user", "content": "stream me"}],
        "extra_body": {"fake": FAST},
        "stream": True,
        "stream_options": {"include_usage": True},
    }

    async def collect() -> tuple[str, str | None, Any, str | None]:
        raw = await sdk.chat.completions.with_raw_response.create(**request)
        stream = raw.parse()
        text, finish, usage = "", None, None
        async for chunk in stream:
            if chunk.usage is not None:
                usage = chunk.usage
            for choice in chunk.choices:
                text += choice.delta.content or ""
                finish = choice.finish_reason or finish
        return text, finish, usage, raw.headers.get("x-switchboard-cache")

    before = writes("exact")
    first = await collect()
    await until_written("exact", before)
    second = await collect()
    assert first[3] == "MISS"
    assert second[3] == "HIT"
    assert second[:3] == first[:3]
    assert first[1] == "stop"
    assert first[2] is not None
    assert upstream(cached) == 1

    # stream is not part of the key: a non-streaming request gets the same answer
    plain = await sdk.chat.completions.with_raw_response.create(
        model="cached",
        messages=[{"role": "user", "content": "stream me"}],
        extra_body={"fake": FAST},
    )
    assert plain.headers["x-switchboard-cache"] == "HIT"
    assert plain.parse().choices[0].message.content == first[0]
    assert upstream(cached) == 1


async def test_no_cache_reads_upstream_but_refreshes_the_entry(cached: Stack) -> None:
    async with cached.http() as http:
        before = writes("exact")
        await http.post(CHAT, json=body())
        await until_written("exact", before)
        before = writes("exact")
        fresh = await http.post(CHAT, json=body(), headers={"cache-control": "no-cache"})
        assert fresh.headers["x-switchboard-cache"] == "BYPASS"
        assert upstream(cached) == 2
        await until_written("exact", before)  # still written
        hit = await http.post(CHAT, json=body())
    assert hit.headers["x-switchboard-cache"] == "HIT"
    assert upstream(cached) == 2
    assert [e.cache_status for e in cached.usage.events] == ["miss", "bypass", "exact_hit"]


async def test_no_store_neither_reads_nor_writes(cached: Stack) -> None:
    async with cached.http() as http:
        before = writes("exact")
        for _ in range(2):
            response = await http.post(CHAT, json=body(), headers={"cache-control": "no-store"})
            assert response.headers["x-switchboard-cache"] == "BYPASS"
        await asyncio.sleep(0.05)
        assert writes("exact") == before
        miss = await http.post(CHAT, json=body())
    assert miss.headers["x-switchboard-cache"] == "MISS"
    assert upstream(cached) == 3


async def test_max_age_refuses_older_entries(cached: Stack) -> None:
    async with cached.http() as http:
        before = writes("exact")
        await http.post(CHAT, json=body())
        await until_written("exact", before)
        await asyncio.sleep(1.1)  # ages are whole seconds
        stale = await http.post(CHAT, json=body(), headers={"cache-control": "max-age=0"})
        assert stale.headers["x-switchboard-cache"] == "MISS"
        hit = await http.post(CHAT, json=body(), headers={"cache-control": "max-age=3600"})
    assert hit.headers["x-switchboard-cache"] == "HIT"
    assert upstream(cached) == 2


async def test_entries_never_cross_teams(cached: Stack) -> None:
    async with cached.http() as http:
        before = writes("exact")
        await http.post(CHAT, json=body())
        await http.post(CHAT, json=body("per-key"))
        await until_written("exact", before + 1)

    async def ask(secret: str, model: str) -> str:
        headers = {"authorization": f"Bearer {secret}"}
        async with cached.http(headers=headers) as http:
            response = await http.post(CHAT, json=body(model))
        assert response.status_code == 200
        return str(response.headers["x-switchboard-cache"])

    assert await ask(OTHER_KEY, "cached") == "HIT"  # team scope: same team shares
    assert await ask(OTHER_TEAM_KEY, "cached") == "MISS"  # never across teams
    assert await ask(OTHER_KEY, "per-key") == "MISS"  # key scope: not even within a team
    assert await ask(API_KEY, "per-key") == "HIT"


@pytest.mark.parametrize(
    ("model", "fake", "status"),
    [
        ("cached", {"scenario": "max_tokens"}, 200),  # finish_reason length
        ("cached", {"scenario": "refusal"}, 200),
        ("cached", {"scenario": "tool_call"}, 200),  # tool calls, not opted in
        ("cached", {"fault": "status", "status": 400}, 400),
        ("cached", {"fault": "mid_stream_error", "fault_after": 2}, 200),
    ],
)
async def test_incomplete_answers_and_errors_are_never_cached(
    cached: Stack, model: str, fake: dict[str, Any], status: int
) -> None:
    async with cached.http() as http:
        for _ in range(2):
            response = await http.post(CHAT, json=body(model, fake=fake, stream=True))
            assert response.status_code == status
            await asyncio.sleep(0.05)
            assert response.headers.get("x-switchboard-cache") in {"MISS", None}
    assert upstream(cached) == 2


async def test_tool_calls_are_cached_when_the_route_opts_in(cached: Stack) -> None:
    async with cached.http() as http:
        before = writes("exact")
        first = await http.post(CHAT, json=body("cached-tools", fake={"scenario": "tool_call"}))
        await until_written("exact", before)
        second = await http.post(CHAT, json=body("cached-tools", fake={"scenario": "tool_call"}))
    assert second.headers["x-switchboard-cache"] == "HIT"
    assert second.json()["choices"] == first.json()["choices"]
    assert first.json()["choices"][0]["finish_reason"] == "tool_calls"


async def test_semantic_hit_above_the_threshold_and_miss_below(cached: Stack) -> None:
    system = {"role": "system", "content": "Answer about the weather."}

    async def ask(text: str, **headers: str) -> Any:
        payload = body("semantic")
        payload["messages"] = [system, {"role": "user", "content": text}]
        async with cached.http(headers=headers) as http:
            return await http.post(CHAT, json=payload)

    before = writes("semantic")
    first = await ask("@angle:0 what is the weather in Paris?")
    assert first.headers["x-switchboard-cache"] == "MISS"
    await until_written("semantic", before)

    near = await ask("@angle:10 Paris weather today?")  # cos 10° ≈ 0.985
    assert near.headers["x-switchboard-cache"] == "SEMANTIC_HIT"
    assert near.json()["choices"] == first.json()["choices"]
    far = await ask("@angle:30 Paris weather in a week?")  # cos 30° ≈ 0.866
    assert far.headers["x-switchboard-cache"] == "MISS"
    assert upstream(cached) == 2
    assert cached.fake.stats.requests["/v1/embeddings"] == 3  # one per lookup, reused to store

    events = cached.usage.events
    assert [e.cache_status for e in events] == ["miss", "semantic_hit", "miss"]
    hit = events[1]
    # the miss paid the answer and an embedding; the hit saved the answer's cost
    assert 0 < hit.saved_usd < events[0].cost_usd
    assert 0 < hit.cost_usd < Decimal("0.000001")  # just the embedding


async def test_semantic_needs_the_same_conversation(cached: Stack) -> None:
    async def ask(system: str, text: str) -> str:
        payload = body("semantic")
        payload["messages"] = [
            {"role": "system", "content": system},
            {"role": "user", "content": text},
        ]
        async with cached.http() as http:
            response = await http.post(CHAT, json=payload)
        return str(response.headers["x-switchboard-cache"])

    before = writes("semantic")
    assert await ask("Be terse.", "@angle:0 hi") == "MISS"
    await until_written("semantic", before)
    assert await ask("Be verbose.", "@angle:0 hi there") == "MISS"  # other system prompt
    assert await ask("Be terse.", "@angle:1 hi there") == "SEMANTIC_HIT"


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def test_redis_down_bypasses_the_cache(make_stack: StackFactory) -> None:
    redis = create_redis(f"redis://127.0.0.1:{_closed_port()}/0")  # the production client
    try:
        async with make_stack(aliases=ALIASES, redis=redis) as stack, stack.http() as http:
            for _ in range(2):
                response = await http.post(CHAT, json=body())
                assert response.status_code == 200
                assert response.headers["x-switchboard-cache"] == "BYPASS"
            assert upstream(stack) == 2
    finally:
        await redis.aclose()


async def test_requests_metric_has_the_cache_label(cached: Stack) -> None:
    def count(cache: str) -> float:
        labels = {
            "alias": "cached",
            "provider": "fake",
            "model": "fake/fake-chat",
            "status": "200",
            "outcome": "success",
            "cache": cache,
        }
        return REGISTRY.get_sample_value("switchboard_requests_total", labels) or 0.0

    misses, hits = count("miss"), count("hit")
    async with cached.http() as http:
        before = writes("exact")
        await http.post(CHAT, json=body(text="metric"))
        await until_written("exact", before)
        await http.post(CHAT, json=body(text="metric"))
    assert (count("miss") - misses, count("hit") - hits) == (1, 1)
