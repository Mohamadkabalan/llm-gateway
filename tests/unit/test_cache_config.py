"""Cache policies in routing.yaml, and how a cache hit is accounted."""

from decimal import Decimal

import pytest

from switchboard.accounting.ledger import RequestLedger, Served
from switchboard.accounting.pricing import load_pricing
from switchboard.accounting.usage import MemoryUsageSink
from switchboard.routing import ConfigError, parse_routing_config
from switchboard.routing.config import CachePolicy, CacheScope, ModelKind
from switchboard.routing.table import RouteRequest, RoutingTable
from switchboard.schemas.chat import ChatRequest
from switchboard.schemas.events import Usage
from tests.support import REPO_ROOT, key_context

BASE = """\
version: 1
providers:
  fake: { type: openai, base_url: "http://fake:8000/v1" }
models:
  fake/chat: { upstream_model: chat }
  fake/embed: { upstream_model: embed, kind: embedding }
aliases:
  embed:
    targets: [{ model: fake/embed }]
"""


def load(aliases: str = "", rules: str = "") -> RoutingTable:
    text = BASE + aliases + (f"rules:\n{rules}" if rules else "")
    return RoutingTable(parse_routing_config(text, env={}))


def problems(aliases: str = "", rules: str = "") -> list[str]:
    with pytest.raises(ConfigError) as caught:
        load(aliases, rules)
    return [str(issue) for issue in caught.value.issues]


def test_alias_cache_policy_reaches_the_plan() -> None:
    table = load(
        """\
  smart:
    targets: [{ model: fake/chat }]
    cache:
      scope: key
      exact: { ttl: 5m }
      semantic: { embedding: embed, threshold: 0.9, ttl: 2h }
      cache_tool_calls: true
"""
    )
    plan = table.plan(RouteRequest(model="smart", kind=ModelKind.CHAT, chat=_chat("smart")))
    cache = plan.cache
    assert cache is not None
    assert cache.scope is CacheScope.KEY
    assert cache.exact is not None
    assert cache.exact.ttl == 300
    assert cache.semantic is not None
    assert (cache.semantic.threshold, cache.semantic.ttl) == (0.9, 7200)
    assert cache.cache_tool_calls


def test_no_cache_and_empty_cache_mean_off() -> None:
    table = load(
        """\
  plain:
    targets: [{ model: fake/chat }]
  empty:
    targets: [{ model: fake/chat }]
    cache: {}
"""
    )
    for alias in ("plain", "empty", "fake/chat"):
        plan = table.plan(RouteRequest(model=alias, kind=ModelKind.CHAT, chat=_chat(alias)))
        assert plan.cache is None


def test_rule_cache_replaces_the_alias_policy() -> None:
    table = load(
        """\
  smart:
    targets: [{ model: fake/chat }]
    cache: { exact: {} }
""",
        """\
  - name: no-cache-for-tagged
    when: { tags_any: [fresh] }
    use: { alias: smart, cache: {} }
  - name: inline-cached
    when: { tags_any: [inline] }
    use: { targets: [{ model: fake/chat }], cache: { exact: { ttl: 1s } } }
""",
    )

    def plan(tags: frozenset[str]) -> CachePolicy | None:
        return table.plan(
            RouteRequest(model="smart", kind=ModelKind.CHAT, chat=_chat("smart"), tags=tags)
        ).cache

    assert plan(frozenset()) is not None
    assert plan(frozenset({"fresh"})) is None
    inline = plan(frozenset({"inline"}))
    assert inline is not None
    assert inline.exact is not None
    assert inline.exact.ttl == 1


@pytest.mark.parametrize(
    ("cache", "expected"),
    [
        ("{ semantic: { embedding: nope } }", "no alias or model named 'nope'"),
        ("{ semantic: { embedding: embd } }", "did you mean 'embed'"),
        ("{ semantic: { embedding: fake/chat } }", "'fake/chat' is not an embedding model"),
        ("{ semantic: { embedding: embed, threshold: 1.5 } }", "less than or equal to 1"),
        ("{ exact: { ttl: 0s } }", "greater than 0"),
        ("{ exact: { tll: 1h } }", "unknown field 'tll'"),
        ("{ scope: tenant, exact: {} }", "'team', 'key' or 'global'"),
    ],
)
def test_invalid_policies_are_reported_with_their_line(cache: str, expected: str) -> None:
    found = problems(f"  smart:\n    targets: [{{ model: fake/chat }}]\n    cache: {cache}\n")
    assert any(expected in p for p in found), found
    assert all(p.startswith("line ") for p in found)


def test_embedding_routes_cannot_cache() -> None:
    found = problems("  vec:\n    targets: [{ model: fake/embed }]\n    cache: { exact: {} }\n")
    assert any("caching applies to chat completions only" in p for p in found)


def test_rule_overrides_are_checked_too() -> None:
    found = problems(
        "",
        "  - name: r\n    use: { alias: embed, cache: { exact: {} } }\n",
    )
    assert any("rules[0].use.cache" in p and "chat completions only" in p for p in found)


def test_global_scope_warns() -> None:
    text = (
        BASE
        + "  g:\n    targets: [{ model: fake/chat }]\n    cache: { scope: global, exact: {} }\n"
    )
    loaded = parse_routing_config(text, env={})
    assert any("shares cached answers between teams" in str(w) for w in loaded.warnings)


def test_shipped_config_caches_the_fake_aliases() -> None:
    loaded = parse_routing_config(
        (REPO_ROOT / "config/routing.yaml").read_text(),
        env={},
        base_dir=REPO_ROOT / "config",
    )
    aliases = loaded.config.aliases
    assert aliases["fake"].cache is None  # stack tests count upstream calls on it
    semantic = aliases["fake-semantic"].cache
    assert semantic is not None
    assert semantic.semantic is not None
    assert semantic.semantic.embedding == "fake-embed"


# --- accounting ---------------------------------------------------------------------------


def _chat(model: str) -> ChatRequest:
    return ChatRequest.model_validate(
        {"model": model, "messages": [{"role": "user", "content": "hi"}]}
    )


def _ledger(sink: MemoryUsageSink) -> RequestLedger:
    prices, _ = load_pricing(REPO_ROOT / "config/pricing/2026-11-27.yaml")
    return RequestLedger(
        key=key_context(),
        sink=sink,
        limiter=None,
        prices=prices,
        request_id="r",
        endpoint="chat",
        requested_model="fake",
        stream=False,
        tags=frozenset(),
        end_user=None,
        received_at=0.0,
    )


def test_a_hit_costs_nothing_and_records_what_it_saved() -> None:
    sink = MemoryUsageSink()
    table = load("  c:\n    targets: [{ model: fake/chat }]\n")
    target = table.target("fake/chat")
    ledger = _ledger(sink)
    cost = ledger.finish(
        Served(
            target=target,
            outcome="success",
            http_status=200,
            usage=Usage(input=100, output=50),  # ignored: no upstream call was made
            cache_status="exact_hit",
            cached=True,
            saved_usd=Decimal("0.0123"),
        )
    )
    assert cost.usd == 0
    (event,) = sink.events
    assert (event.cache_status, event.cost_usd, event.saved_usd) == (
        "exact_hit",
        Decimal(0),
        Decimal("0.0123"),
    )
    assert event.input_tokens is None
    assert event.output_tokens is None


def test_side_usage_is_charged_to_the_request() -> None:
    sink = MemoryUsageSink()
    priced = (
        BASE.replace("version: 1\n", "version: 1\npricing: pricing/2026-11-27.yaml\n")
        .replace("fake/chat:", "fake/fake-chat:")
        .replace("fake/embed:", "fake/fake-embed:")
        .replace("model: fake/embed", "model: fake/fake-embed")
    )
    table = RoutingTable(parse_routing_config(priced, env={}, base_dir=REPO_ROOT / "config"))
    embed, chat = table.target("fake/fake-embed"), table.target("fake/fake-chat")
    assert embed is not None
    assert chat is not None
    ledger = _ledger(sink)
    ledger.add_side_usage(embed, Usage(input=1_000_000))  # $0.02 at text-embedding-3-small
    total = ledger.finish(
        Served(target=chat, outcome="success", http_status=200, usage=Usage(input=1_000_000))
    )
    assert ledger.completion_cost.usd == Decimal(2)  # priced like Sonnet 5.5: $2 / MTok
    assert total.usd == Decimal("2.02")
    assert sink.events[0].cost_usd == Decimal("2.02")
