"""The prompt registry's templates and lookups (PLAN.md §12, Phase 7 acceptance)."""

from typing import Any

import pytest

from switchboard.prompts.store import MemoryPromptStore
from switchboard.prompts.template import (
    RenderError,
    TemplateError,
    parse_template,
    render,
    variables_in,
)

TRIAGE = [
    {"role": "system", "content": "You triage support tickets for {{product}}."},
    {"role": "user", "content": "Ticket from {{ customer }}: {{question}}"},
]


def test_variables_are_found_with_optional_spaces() -> None:
    assert variables_in("{{a}} {{ b }} {{  c_1  }} {{1x}} {{a-b}} {single}") == {"a", "b", "c_1"}
    assert parse_template(TRIAGE).variables == ("customer", "product", "question")


def test_render_substitutes_every_placeholder() -> None:
    rendered = render(
        parse_template(TRIAGE),
        {"product": "Switchboard", "customer": "Ada", "question": "Why a 429?"},
    )
    assert rendered == [
        {"role": "system", "content": "You triage support tickets for Switchboard."},
        {"role": "user", "content": "Ticket from Ada: Why a 429?"},
    ]


@pytest.mark.parametrize(
    ("values", "missing", "extra"),
    [
        ({"product": "x", "customer": "y"}, ["question"], []),
        ({"product": "x", "customer": "y", "question": "z", "tone": "kind"}, [], ["tone"]),
        ({}, ["customer", "product", "question"], []),
    ],
)
def test_missing_or_extra_variables_are_errors(
    values: dict[str, Any], missing: list[str], extra: list[str]
) -> None:
    with pytest.raises(RenderError) as caught:
        render(parse_template(TRIAGE), values)
    assert caught.value.missing == missing
    assert caught.value.extra == extra
    message = str(caught.value)
    for name in (*missing, *extra):
        assert name in message


def test_values_are_never_expanded() -> None:
    template = parse_template([{"role": "user", "content": "{{a}} and {{b}}"}])
    rendered = render(template, {"a": "{{b}}", "b": "B"})
    assert rendered[0]["content"] == "{{b}} and B"  # one pass: no injection into b


def test_scalar_values_are_text() -> None:
    template = parse_template([{"role": "user", "content": "{{n}} {{x}} {{ok}}"}])
    assert render(template, {"n": 3, "x": 1.5, "ok": True})[0]["content"] == "3 1.5 true"
    with pytest.raises(RenderError):
        render(template, {"n": [1], "x": 1, "ok": False})


@pytest.mark.parametrize(
    ("messages", "declared", "problem"),
    [
        ([], None, "non-empty list"),
        ("hello", None, "non-empty list"),
        ([{"role": "user"}], None, "exactly 'role' and 'content'"),
        ([{"role": "tool", "content": "x"}], None, "role must be one of"),
        ([{"role": "user", "content": ""}], None, "non-empty string"),
        ([{"role": "user", "content": "{{a}}"}], ["b"], "used but not declared: a"),
        ([{"role": "user", "content": "{{a}}"}], ["a", "b"], "declared but not used: b"),
    ],
)
def test_invalid_templates(messages: Any, declared: list[str] | None, problem: str) -> None:
    with pytest.raises(TemplateError, match=problem):
        parse_template(messages, declared)


async def test_pinning_a_version_vs_following_a_label() -> None:
    store = MemoryPromptStore()
    v1 = store.add("triage", [{"role": "user", "content": "v1 {{q}}"}], labels=("production",))
    v2 = store.add("triage", [{"role": "user", "content": "v2 {{q}}"}], labels=("staging",))
    assert (v1, v2) == (1, 2)

    production = await store.resolve("triage")  # the default label
    assert production is not None
    assert (production.version, production.label) == (1, "production")
    staging = await store.resolve("triage", label="staging")
    assert staging is not None
    assert staging.version == 2

    store.labels[("triage", "production")] = 2  # roll forward: move the label
    moved = await store.resolve("triage", label="production")
    assert moved is not None
    assert moved.version == 2
    pinned = await store.resolve("triage", version=1)  # a pin never moves
    assert pinned is not None
    assert pinned.version == 1
    assert pinned.template.messages[0][1] == "v1 {{q}}"

    assert await store.resolve("triage", version=9) is None
    assert await store.resolve("triage", label="nope") is None
    assert await store.resolve("unknown") is None
