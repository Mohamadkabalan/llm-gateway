"""Cache keys (PLAN.md §15.1): equivalent requests share a key, any change that can
change the answer gives another, and scopes never share one."""

import random
import uuid
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from switchboard.cache.control import parse_cache_control
from switchboard.cache.keys import cache_keys, canonical_request, final_user_text, scope_id
from switchboard.routing.config import (
    CacheScope,
    Capabilities,
    ModelDefaults,
    ModelKind,
    Timeouts,
)
from switchboard.routing.table import ModelTarget
from switchboard.schemas.chat import ChatRequest

TARGET = ModelTarget(
    name="fake/fake-chat",
    provider="fake",
    upstream_model="fake-chat",
    kind=ModelKind.CHAT,
    capabilities=Capabilities(),
    defaults=ModelDefaults(max_tokens=64),
    timeouts=Timeouts(),
)
OTHER_TARGET = ModelTarget(
    name="fake/other",
    provider="fake",
    upstream_model="other",
    kind=ModelKind.CHAT,
    capabilities=Capabilities(),
    defaults=ModelDefaults(max_tokens=64),
    timeouts=Timeouts(),
)
SCOPE = "t:team-a"
USER = [{"role": "user", "content": "hi"}]
TOOL = {
    "type": "function",
    "function": {"name": "weather", "parameters": {"type": "object", "properties": {}}},
}


def chat(**fields: Any) -> ChatRequest:
    body: dict[str, Any] = {"model": "fake", "messages": [{"role": "user", "content": "hi"}]}
    body.update(fields)
    return ChatRequest.model_validate(body)


def key(request: ChatRequest, scope: str = SCOPE, target: ModelTarget = TARGET) -> str:
    return cache_keys(request, scope, target).exact


BASE = key(chat())


@pytest.mark.parametrize(
    "fields",
    [
        {"model": "another-alias"},  # the primary target is keyed, not the alias name
        {"stream": True},
        {"stream": True, "stream_options": {"include_usage": True}},
        {"user": "end-user-42"},
        {"metadata": {"trace": "x"}, "store": False, "service_tier": "auto"},
        {"safety_identifier": "u1", "prompt_cache_key": "k"},
        {"temperature": 1},  # the default, as an int
        {"temperature": 1.0, "top_p": 1, "presence_penalty": 0, "frequency_penalty": 0.0},
        {"max_tokens": 64},  # the target's default made explicit
        {"max_completion_tokens": 64},
        {"tools": []},
        {"tool_choice": "none"},  # no tools: tool settings are irrelevant
        {"parallel_tool_calls": False},
        {"response_format": {"type": "text"}},
        {"stop": None},
        {"messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]},
        {"messages": [{"role": "user", "content": "hi", "name": None}]},
    ],
)
def test_equivalent_requests_share_a_key(fields: dict[str, Any]) -> None:
    assert key(chat(**fields)) == BASE


def test_stop_string_equals_a_one_element_list() -> None:
    assert key(chat(stop="END")) == key(chat(stop=["END"]))


def test_tool_defaults_are_explicit() -> None:
    plain = key(chat(tools=[TOOL]))
    assert key(chat(tools=[TOOL], tool_choice="auto", parallel_tool_calls=True)) == plain
    assert key(chat(tools=[TOOL], tool_choice="required")) != plain
    assert key(chat(tools=[TOOL], parallel_tool_calls=False)) != plain


@pytest.mark.parametrize(
    "fields",
    [
        {"messages": [{"role": "user", "content": "hi!"}]},
        {
            "messages": [
                {"role": "system", "content": "be brief"},
                {"role": "user", "content": "hi"},
            ]
        },
        {"messages": [{"role": "developer", "content": "hi"}]},
        {"messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}] * 2}]},
        {"temperature": 0.2},
        {"top_p": 0.5},
        {"presence_penalty": 0.1},
        {"max_tokens": 65},
        {"max_completion_tokens": 10},
        {"stop": ["END"]},
        {"tools": [TOOL]},
        {"response_format": {"type": "json_object"}},
        {"reasoning_effort": "high"},
        {"seed": 7},  # unknown to the schema, kept
        {"provider_options": {"anthropic": {"top_k": 5}}},
        {"fake": {"scenario": "refusal"}},
    ],
)
def test_output_affecting_changes_change_the_key(fields: dict[str, Any]) -> None:
    assert key(chat(**fields)) != BASE


def test_scope_and_target_are_part_of_the_key() -> None:
    request = chat()
    assert key(request, "t:team-b") != BASE
    assert key(request, "k:some-key") != BASE
    assert key(request, "g") != BASE
    assert key(request, target=OTHER_TARGET) != BASE


def test_scope_ids_never_collide() -> None:
    team, key_id = uuid.uuid4(), uuid.uuid4()
    ids = {scope_id(scope, team_id=team, key_id=key_id) for scope in CacheScope}
    assert ids == {f"t:{team}", f"k:{key_id}", "g"}


def test_context_fingerprint_ignores_only_the_final_turn_content() -> None:
    def context(*messages: dict[str, Any], **fields: Any) -> bytes:
        return cache_keys(chat(messages=list(messages), **fields), SCOPE, TARGET).context

    system = {"role": "system", "content": "you are terse"}
    a = context(system, {"role": "user", "content": "weather in Paris?"})
    assert a == context(system, {"role": "user", "content": "what's the weather in Paris"})
    assert a != context(
        {"role": "system", "content": "you are chatty"}, {"role": "user", "content": "x"}
    )
    assert a != context({"role": "user", "content": "weather in Paris?"})
    assert a != context(system, {"role": "user", "content": "x"}, temperature=0.3)
    assert a != context(system, {"role": "user", "content": "x"}, tools=[TOOL])
    other_scope = cache_keys(
        chat(messages=[system, {"role": "user", "content": "x"}]), "t:other", TARGET
    ).context
    assert a != other_scope


@given(st.randoms(use_true_random=False))
def test_key_does_not_depend_on_field_order(rng: random.Random) -> None:
    body: dict[str, Any] = {
        "model": "fake",
        "messages": [{"role": "user", "content": "hi", "name": "a"}],
        "temperature": 0.3,
        "stop": ["x"],
        "tools": [TOOL],
        "seed": 1,
    }
    items = list(body.items())
    rng.shuffle(items)
    shuffled = dict(items)
    message = list(body["messages"][0].items())
    rng.shuffle(message)
    shuffled["messages"] = [dict(message)]
    assert key(ChatRequest.model_validate(shuffled)) == key(ChatRequest.model_validate(body))


def test_canonical_form_makes_defaults_explicit() -> None:
    canonical = canonical_request(chat(), TARGET)
    assert canonical["temperature"] == 1.0
    assert canonical["max_output_tokens"] == 64
    assert "model" not in canonical
    assert "stream" not in canonical


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ({"role": "user", "content": "hello"}, "hello"),
        (
            {
                "role": "user",
                "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}],
            },
            "a\nb",
        ),
        ({"role": "user", "content": ""}, None),
        ({"role": "user", "content": [{"type": "image_url", "image_url": {"url": "x"}}]}, None),
        (
            {
                "role": "user",
                "content": [{"type": "text", "text": "a"}, {"type": "image_url", "image_url": {}}],
            },
            None,
        ),
        ({"role": "tool", "content": "42", "tool_call_id": "c1"}, None),
        ({"role": "assistant", "content": "hi"}, None),
    ],
)
def test_final_user_text(message: dict[str, Any], expected: str | None) -> None:
    assert final_user_text(chat(messages=[message])) == expected


@pytest.mark.parametrize(
    ("header", "read", "write", "max_age"),
    [
        (None, True, True, None),
        ("", True, True, None),
        ("no-cache", False, True, None),
        ("No-Store", False, False, None),
        ("max-age=60", True, True, 60.0),
        ("max-age=0", True, True, 0.0),
        ('max-age="30", no-cache', False, True, 30.0),
        ("max-age=60, max-age=10", True, True, 10.0),
        ("max-age=abc, private", True, True, None),
        ("max-age=-5", True, True, None),
    ],
)
def test_cache_control(header: str | None, read: bool, write: bool, max_age: float | None) -> None:
    control = parse_cache_control(header)
    assert (control.read, control.write, control.max_age) == (read, write, max_age)
