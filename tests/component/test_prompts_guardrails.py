"""Phase 7 acceptance on real sockets: prompt_ref rendering, GET /v1/prompts, pinning vs
labels, and guardrails between the client and the (fake) provider.

"The provider receives redacted text" is checked in the fake provider's record of the
bodies it received.
"""

from collections.abc import AsyncIterator
from typing import Any

import fakeredis
import pytest

from switchboard.prompts.store import MemoryPromptStore
from tests.component.conftest import Stack, StackFactory

CHAT = "/v1/chat/completions"
FAST = {"ttft_ms": 0, "interval_ms": 0}
ALIASES = """\
  guarded:
    targets: [{ model: fake/fake-chat }]
    guardrails: [pii]
  strict:
    targets: [{ model: fake/fake-chat }]
    guardrails: [words]
  guarded-cached:
    targets: [{ model: fake/fake-chat }]
    guardrails: [pii]
    cache: { exact: { ttl: 1m } }
"""
GUARDRAILS = """\
  pii:
    plugin: switchboard.guardrails.pii:PIIRedactor
    config: { entities: [email, phone], apply_to: [request, response] }
  words:
    plugin: switchboard.guardrails.blocklist:Blocklist
    config: { terms: [project nightingale] }
"""
TRIAGE = [
    {"role": "system", "content": "You triage tickets for {{product}}."},
    {"role": "user", "content": "{{question}}"},
]


@pytest.fixture
def prompts() -> MemoryPromptStore:
    store = MemoryPromptStore()
    store.add("triage", TRIAGE, labels=("production",))
    store.add(
        "triage",
        [
            {"role": "system", "content": "v2 for {{product}}."},
            {"role": "user", "content": "{{question}}"},
        ],
        labels=("staging",),
    )
    return store


@pytest.fixture
async def stack(make_stack: StackFactory, prompts: MemoryPromptStore) -> AsyncIterator[Stack]:
    async with make_stack(
        aliases=ALIASES, guardrails=GUARDRAILS, prompts=prompts, redis=fakeredis.FakeAsyncRedis()
    ) as running:
        yield running


def upstream_messages(stack: Stack) -> list[dict[str, Any]]:
    return list(stack.fake.stats.recent[-1]["body"]["messages"])


def upstream_calls(stack: Stack) -> int:
    return stack.fake.stats.requests[CHAT]


# --- prompts ---------------------------------------------------------------------------


async def test_prompt_ref_renders_into_the_request(stack: Stack) -> None:
    async with stack.http() as http:
        response = await http.post(
            CHAT,
            json={
                "model": "fake",
                "prompt_ref": {
                    "name": "triage",
                    "variables": {"product": "Switchboard", "question": "Why a 429?"},
                },
                "messages": [{"role": "assistant", "content": "Let me check."}],
                "fake": FAST,
            },
        )
    assert response.status_code == 200, response.text
    sent = upstream_messages(stack)
    assert sent == [
        {"role": "system", "content": "You triage tickets for Switchboard."},
        {"role": "user", "content": "Why a 429?"},
        {"role": "assistant", "content": "Let me check."},
    ]
    assert "prompt_ref" not in stack.fake.stats.recent[-1]["body"]
    (event,) = stack.usage.events
    assert (event.prompt_name, event.prompt_version) == ("triage", 1)


@pytest.mark.parametrize(
    ("ref", "version", "first"),
    [
        ({"name": "triage"}, 1, "You triage tickets for X."),  # label production
        ({"name": "triage", "label": "staging"}, 2, "v2 for X."),
        ({"name": "triage", "version": 1}, 1, "You triage tickets for X."),
    ],
)
async def test_labels_and_pins_select_versions(
    stack: Stack, ref: dict[str, Any], version: int, first: str
) -> None:
    body = {"model": "fake", "prompt_ref": {**ref, "variables": {"product": "X", "question": "q"}}}
    async with stack.http() as http:
        assert (await http.post(CHAT, json={**body, "fake": FAST})).status_code == 200
    assert upstream_messages(stack)[0]["content"] == first
    assert stack.usage.events[-1].prompt_version == version


async def test_moving_a_label_moves_new_requests_but_not_pins(
    stack: Stack, prompts: MemoryPromptStore
) -> None:
    variables = {"product": "X", "question": "q"}
    async with stack.http() as http:
        prompts.labels[("triage", "production")] = 2  # roll forward
        await http.post(
            CHAT,
            json={
                "model": "fake",
                "prompt_ref": {"name": "triage", "variables": variables},
                "fake": FAST,
            },
        )
        assert upstream_messages(stack)[0]["content"] == "v2 for X."
        pinned = {"name": "triage", "version": 1, "variables": variables}
        await http.post(CHAT, json={"model": "fake", "prompt_ref": pinned, "fake": FAST})
        assert upstream_messages(stack)[0]["content"] == "You triage tickets for X."


@pytest.mark.parametrize(
    ("ref", "status", "code", "words"),
    [
        (
            {"name": "triage", "variables": {"product": "X"}},
            400,
            "invalid_prompt_variables",
            ["missing: question"],
        ),
        (
            {"name": "triage", "variables": {"product": "X", "question": "q", "tone": "warm"}},
            400,
            "invalid_prompt_variables",
            ["unknown: tone"],
        ),
        ({"name": "nope", "variables": {}}, 404, "prompt_not_found", ["nope", "production"]),
        ({"name": "triage", "version": 7}, 404, "prompt_not_found", ["version 7"]),
        (
            {"name": "triage", "version": 1, "label": "staging"},
            400,
            "invalid_prompt_ref",
            ["not both"],
        ),
        ({"name": "triage", "colour": "red"}, 400, "invalid_prompt_ref", ["colour"]),
    ],
)
async def test_prompt_errors_are_clear(
    stack: Stack, ref: dict[str, Any], status: int, code: str, words: list[str]
) -> None:
    async with stack.http() as http:
        response = await http.post(CHAT, json={"model": "fake", "prompt_ref": ref})
    assert response.status_code == status
    error = response.json()["error"]
    assert error["code"] == code
    for word in words:
        assert word in error["message"]
    assert upstream_calls(stack) == 0
    assert stack.usage.events[-1].status == ("unavailable" if status >= 500 else "invalid_request")


async def test_get_prompt_returns_the_template(stack: Stack) -> None:
    async with stack.http() as http:
        production = await http.get("/v1/prompts/triage")
        pinned = await http.get("/v1/prompts/triage", params={"version": 2})
        missing = await http.get("/v1/prompts/triage", params={"label": "canary"})
        anonymous = await http.get("/v1/prompts/triage", headers={"authorization": ""})
    assert production.json() == {
        "object": "prompt",
        "name": "triage",
        "version": 1,
        "label": "production",
        "variables": ["product", "question"],
        "messages": TRIAGE,
    }
    assert pinned.json()["version"] == 2
    assert pinned.json()["label"] is None
    assert missing.status_code == 404
    assert anonymous.status_code == 401


# --- guardrails ---------------------------------------------------------------------------


async def test_the_provider_receives_redacted_text(stack: Stack) -> None:
    async with stack.http() as http:
        response = await http.post(
            CHAT,
            json={
                "model": "guarded",
                "messages": [
                    {"role": "system", "content": "Reply to ada@example.com."},
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": "My number is (415) 555-2671"}],
                    },
                ],
                "fake": FAST,
            },
        )
    assert response.status_code == 200
    sent = upstream_messages(stack)
    assert sent[0]["content"] == "Reply to [EMAIL]."
    assert sent[1]["content"] == [{"type": "text", "text": "My number is [PHONE]"}]
    assert "ada@example.com" not in str(stack.fake.stats.recent[-1]["body"])


@pytest.mark.parametrize("stream", [False, True])
async def test_answers_are_redacted_across_chunk_boundaries(stack: Stack, stream: bool) -> None:
    chunks = ["Sure, write to ad", "a@exam", "ple.com or call +1 415", " 555 2671", ". Bye!"]
    sdk = stack.sdk()
    request: dict[str, Any] = {
        "model": "guarded",
        "messages": [{"role": "user", "content": "contact?"}],
        "extra_body": {"fake": {**FAST, "text": chunks}},
    }
    if stream:
        text, finish = "", None
        async for chunk in await sdk.chat.completions.create(**request, stream=True):
            for choice in chunk.choices:
                text += choice.delta.content or ""
                finish = choice.finish_reason or finish
    else:
        completion = await sdk.chat.completions.create(**request)
        text, finish = (
            completion.choices[0].message.content or "",
            completion.choices[0].finish_reason,
        )
    assert text == "Sure, write to [EMAIL] or call [PHONE]. Bye!"
    assert finish == "stop"


async def test_a_blocked_request_never_reaches_the_provider(stack: Stack) -> None:
    async with stack.http() as http:
        response = await http.post(
            CHAT,
            json={
                "model": "strict",
                "messages": [{"role": "user", "content": "Status of Project Nightingale?"}],
            },
        )
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "guardrail_blocked"
    assert "'words'" in error["message"]
    assert upstream_calls(stack) == 0
    assert stack.usage.events[-1].status == "guardrail_blocked"


@pytest.mark.parametrize("stream", [False, True])
async def test_a_blocked_answer_ends_with_content_filter(stack: Stack, stream: bool) -> None:
    chunks = ["The codename is Project ", "Nightingale", " and it ships soon."]
    async with stack.http() as http:
        response = await http.post(
            CHAT,
            json={
                "model": "strict",
                "messages": [{"role": "user", "content": "what is the codename?"}],
                "stream": stream,
                "fake": {**FAST, "text": chunks},
            },
        )
    assert response.status_code == 200
    body = response.text
    assert "Nightingale" not in body
    assert "ships soon" not in body
    assert "content_filter" in body


async def test_cached_answers_are_the_redacted_ones(stack: Stack) -> None:
    body = {
        "model": "guarded-cached",
        "messages": [{"role": "user", "content": "contact?"}],
        "fake": {**FAST, "text": ["mail ops@example.com"]},
    }
    async with stack.http() as http:
        first = await http.post(CHAT, json=body)
        for _ in range(50):  # the cache write lands just after the response
            second = await http.post(CHAT, json=body)
            if second.headers.get("x-switchboard-cache") == "HIT":
                break
    assert first.json()["choices"][0]["message"]["content"] == "mail [EMAIL]"
    assert second.headers["x-switchboard-cache"] == "HIT"
    assert second.json()["choices"][0]["message"]["content"] == "mail [EMAIL]"
