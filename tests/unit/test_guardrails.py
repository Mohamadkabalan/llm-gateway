"""Guardrails (PLAN.md §12, Phase 7 acceptance): the PII corpus, streaming redaction under
random chunk splits, the guard over response events, blocklists, and config wiring.

The corpus is the redactor's documentation: what it catches, what it leaves alone, and
the known misses and false positives (docs/GUARDRAILS.md quotes them).
"""

import random
import re

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from switchboard.guardrails.base import Block, RequestContext, ResponseGuard
from switchboard.guardrails.blocklist import Blocklist
from switchboard.guardrails.patterns import StreamMatcher, apply_all
from switchboard.guardrails.pii import PIIRedactor
from switchboard.guardrails.registry import build_guardrail
from switchboard.routing import ConfigError, parse_routing_config
from switchboard.routing.config import GuardrailConfig, ModelKind
from switchboard.routing.table import RouteRequest, RoutingTable
from switchboard.schemas.chat import ChatRequest
from switchboard.schemas.events import Finish, FinishReason, TextDelta, Usage

CTX = RequestContext(request_id="r", team="t", key="k", route="smart")
PII = PIIRedactor("pii", {})

# --- the corpus --------------------------------------------------------------------------

EMAILS = [
    "ada@example.com",
    "Ada.Lovelace+billing@mail.example.co.uk",
    "x_y-z@sub.domain.io",
    "support@switchboard.dev",
    "obrien@example.org",
]
PHONES = [
    "(415) 555-2671",
    "415-555-2671",
    "415.555.2671",
    "+1 415 555 2671",
    "+44 20 7946 0958",
    "020 7946 0958",
    "+14155552671",
]
CLEAN = [
    "Meet at 10:30 on 2026-11-30.",
    "Order 4155552671 shipped.",  # a digit run without separators is not a phone number
    "Server 192.168.100.200 is up.",
    "Version 3.10.1234 released.",
    "Price: 1,234,567.89 USD",
    "Email me at ada at example dot com.",
    "user@localhost has no domain",
    "foo@bar is not an address",
    "The year 1999 and the number 42.",
]
# Documented limits: misses...
KNOWN_MISSES = [
    "Call 4155552671",  # an unseparated 10-digit number (order-number lookalike)
    "write to ada [at] example.com",  # obfuscated addresses
    "dial 555-2671",  # a 7-digit local number without area code
    "+33 1 23 45 67 89",  # numbers written in pairs (French style)
]
# ...and false positives.
KNOWN_FALSE_POSITIVES = [
    "invoice 12 345 678 due",  # grouped digits that look like a phone number
    "tracking 1234-567-890",
]


@pytest.mark.parametrize("email", EMAILS)
def test_emails_are_redacted(email: str) -> None:
    text, count = PII.redact(f"Write to {email}, please.")
    assert text == "Write to [EMAIL], please."
    assert count == 1


@pytest.mark.parametrize("phone", PHONES)
def test_phone_numbers_are_redacted(phone: str) -> None:
    text, count = PII.redact(f"Call {phone} today.")
    assert text == "Call [PHONE] today."
    assert count == 1


@pytest.mark.parametrize("text", CLEAN)
def test_clean_text_is_untouched(text: str) -> None:
    assert PII.redact(text) == (text, 0)


@pytest.mark.parametrize("text", KNOWN_MISSES)
def test_known_misses(text: str) -> None:
    assert PII.redact(text)[1] == 0


@pytest.mark.parametrize("text", KNOWN_FALSE_POSITIVES)
def test_known_false_positives(text: str) -> None:
    assert "[PHONE]" in PII.redact(text)[0]


def test_entities_can_be_chosen() -> None:
    emails_only = PIIRedactor("e", {"entities": ["email"]})
    assert emails_only.redact("ada@example.com, 415-555-2671") == ("[EMAIL], 415-555-2671", 1)


# --- streaming: identical to the whole text, under any split -------------------------------

_PIECES = [*EMAILS, *PHONES, *CLEAN, " ", ", ", ".", "\n", "word", "+", "@", "-", "1234"]


@settings(max_examples=300, deadline=None)
@given(st.lists(st.sampled_from(_PIECES), min_size=1, max_size=40), st.randoms())
def test_stream_redaction_matches_whole_text_under_random_splits(
    pieces: list[str], rng: random.Random
) -> None:
    text = "".join(pieces)
    expected, count = PII.redact(text)
    cuts = sorted(rng.sample(range(1, len(text)), k=min(len(text) - 1, rng.randint(0, 12))))
    chunks = [text[a:b] for a, b in zip([0, *cuts], [*cuts, len(text)], strict=True)]
    matcher = StreamMatcher(PII.pattern, PII.replace, PII.hold)
    streamed = "".join(matcher.feed(chunk) for chunk in chunks) + matcher.flush()
    assert streamed == expected
    assert matcher.matches == count


def test_one_character_at_a_time() -> None:
    text = "Ping ada@example.com or (415) 555-2671 now."
    matcher = StreamMatcher(PII.pattern, PII.replace, PII.hold)
    streamed = "".join(matcher.feed(c) for c in text) + matcher.flush()
    assert streamed == "Ping [EMAIL] or [PHONE] now."


def test_holdback_releases_text_that_cannot_be_a_match() -> None:
    matcher = StreamMatcher(PII.pattern, PII.replace, hold=16)
    released = matcher.feed("x" * 100)
    assert released == "x" * 84  # all but the holdback window
    assert matcher.flush() == "x" * 16


def test_apply_all_counts_matches() -> None:
    assert apply_all(re.compile("a"), lambda _: "b", "banana") == ("bbnbnb", 3)


# --- the guard over response events ------------------------------------------------------


def run_guard(guard: ResponseGuard, events: list[object]) -> tuple[str, FinishReason | None]:
    text, finish = "", None
    for event in events:
        for out in guard.apply(event):  # type: ignore[arg-type]
            if isinstance(out, TextDelta):
                text += out.text
            elif isinstance(out, Finish):
                finish = out.reason
    return text, finish


def deltas(*parts: str) -> list[object]:
    return [TextDelta(p) for p in parts]


def test_response_guard_redacts_across_deltas_and_flushes_at_finish() -> None:
    guard = ResponseGuard.for_request([PII], CTX)
    assert guard is not None
    events = [
        *deltas("Mail ada@exa", "mple.com or call 415-5", "55-2671."),
        Finish(FinishReason.STOP),
        Usage(1, output=2),
    ]
    assert run_guard(guard, events) == ("Mail [EMAIL] or call [PHONE].", FinishReason.STOP)


def test_chained_filters_see_each_others_output() -> None:
    blocklist = Blocklist("words", {"terms": ["EMAIL"]})  # the redactor's own placeholder
    guard = ResponseGuard.for_request([PII, blocklist], CTX)
    assert guard is not None
    text, finish = run_guard(guard, [*deltas("hi ada@example.com bye"), Finish(FinishReason.STOP)])
    assert finish is FinishReason.CONTENT_FILTER
    assert "ada@" not in text
    assert guard.blocked_by == "words"


def test_a_block_ends_the_answer_and_ignores_what_follows() -> None:
    guard = ResponseGuard.for_request([Blocklist("b", {"terms": ["project nightingale"]})], CTX)
    assert guard is not None
    events = [
        *deltas("The plan is Project Night", "ingale and more", " text"),
        Finish(FinishReason.STOP),
    ]
    text, finish = run_guard(guard, events)
    assert finish is FinishReason.CONTENT_FILTER
    assert "ightingale" not in text
    assert list(guard.apply(TextDelta("late"))) == []


def test_request_only_guardrails_add_no_response_filter() -> None:
    assert ResponseGuard.for_request([PIIRedactor("p", {"apply_to": ["request"]})], CTX) is None


# --- request hooks ------------------------------------------------------------------------


def chat(*contents: object) -> ChatRequest:
    return ChatRequest.model_validate(
        {"model": "m", "messages": [{"role": "user", "content": c} for c in contents]}
    )


async def test_requests_are_redacted_in_strings_and_text_parts() -> None:
    request = chat(
        "mail ada@example.com",
        [
            {"type": "text", "text": "call 415-555-2671"},
            {"type": "image_url", "image_url": {"url": "u"}},
        ],
        "nothing here",
    )
    redacted = await PII.check_request(request, CTX)
    assert isinstance(redacted, ChatRequest)
    assert redacted.messages[0].content == "mail [EMAIL]"
    assert redacted.messages[1].content == [
        {"type": "text", "text": "call [PHONE]"},
        {"type": "image_url", "image_url": {"url": "u"}},
    ]
    assert redacted.messages[2] is request.messages[2]
    assert request.messages[0].content == "mail ada@example.com"  # the original is untouched


async def test_clean_requests_are_returned_as_is() -> None:
    request = chat("hello there")
    assert await PII.check_request(request, CTX) is request


async def test_blocklist_blocks_whole_words_ignoring_case() -> None:
    blocklist = Blocklist("b", {"terms": ["Nightingale"]})
    assert isinstance(await blocklist.check_request(chat("about NIGHTINGALE?"), CTX), Block)
    assert isinstance(await blocklist.check_request(chat("nightingales sing"), CTX), ChatRequest)


# --- config ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("plugin", "config", "problem"),
    [
        ("switchboard.nope:X", {}, "cannot import switchboard.nope"),
        ("switchboard.guardrails.pii:Nope", {}, "has no class Nope"),
        ("switchboard.guardrails.pii:PIIRedactor", {"entities": ["ssn"]}, "entities must be"),
        ("switchboard.guardrails.pii:PIIRedactor", {"apply_to": ["logs"]}, "apply_to must be"),
        ("switchboard.guardrails.pii:PIIRedactor", {"color": "red"}, "unknown option"),
        ("switchboard.guardrails.blocklist:Blocklist", {}, "at least one term"),
        ("switchboard.guardrails.base:Block", {}, "invalid config"),
    ],
)
def test_bad_plugins_and_options(plugin: str, config: dict[str, object], problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        build_guardrail("g", GuardrailConfig(plugin=plugin, config=config))


BASE = """\
version: 1
providers:
  fake: { type: openai, base_url: "http://fake:8000/v1" }
models:
  fake/chat: { upstream_model: chat }
  fake/embed: { upstream_model: embed, kind: embedding }
"""
GUARDS = """\
guardrails:
  pii:
    plugin: switchboard.guardrails.pii:PIIRedactor
  words:
    plugin: switchboard.guardrails.blocklist:Blocklist
    config: { terms: [secret] }
  audit:
    plugin: switchboard.guardrails.pii:PIIRedactor
    config: { entities: [email], apply_to: [response] }
"""


def test_guardrails_combine_defaults_alias_and_rule() -> None:
    text = (
        BASE
        + "defaults:\n  guardrails: [pii]\n"
        + "aliases:\n  a:\n    targets: [{ model: fake/chat }]\n    guardrails: [words, pii]\n"
        + "  plain:\n    targets: [{ model: fake/chat }]\n"
        + "rules:\n  - name: tagged\n    when: { tags_any: [audit] }\n"
        + "    use: { alias: a, guardrails: [audit] }\n"
        + GUARDS
    )
    table = RoutingTable(parse_routing_config(text, env={}))

    def names(model: str, tags: frozenset[str] = frozenset()) -> list[str]:
        request = ChatRequest.model_validate(
            {"model": model, "messages": [{"role": "user", "content": "x"}]}
        )
        plan = table.plan(RouteRequest(model=model, kind=ModelKind.CHAT, chat=request, tags=tags))
        return [g.name for g in plan.guardrails]

    assert names("plain") == ["pii"]
    assert names("a") == ["pii", "words"]  # defaults first, no duplicates
    assert names("a", frozenset({"audit"})) == ["pii", "words", "audit"]
    assert names("fake/chat") == ["pii"]


def test_unknown_guardrail_references_are_config_errors() -> None:
    text = (
        BASE
        + "defaults:\n  guardrails: [pi]\n"
        + "aliases:\n  a:\n    targets: [{ model: fake/chat }]\n    guardrails: [nope]\n"
        + "  e:\n    targets: [{ model: fake/embed }]\n    guardrails: [pii]\n"
        + GUARDS
    )
    with pytest.raises(ConfigError) as caught:
        parse_routing_config(text, env={})
    problems = [str(issue) for issue in caught.value.issues]
    assert any("defaults.guardrails[0]" in p and "did you mean 'pii'" in p for p in problems)
    assert any("aliases.a.guardrails[0]" in p and "unknown guardrail 'nope'" in p for p in problems)
    assert any("aliases.e.guardrails" in p and "chat only" in p for p in problems)
    assert all(p.startswith("line ") for p in problems)


def test_bad_plugin_is_a_config_error_with_its_line() -> None:
    text = (
        BASE
        + "guardrails:\n  pii:\n"
        + "    plugin: switchboard.guardrails.pii:PIIRedactor\n"
        + "    config: { entities: [ssn] }\n"
    )
    with pytest.raises(ConfigError) as caught:
        parse_routing_config(text, env={})
    (issue,) = caught.value.issues
    assert str(issue).startswith("line 9, guardrails.pii.plugin")
    assert "entities must be" in str(issue)
