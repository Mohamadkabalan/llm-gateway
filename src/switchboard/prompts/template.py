"""Prompt templates: messages with ``{{variable}}`` placeholders (PLAN.md §12).

Substitution is logic-free, so there is nothing to inject: no expressions, loops,
filters or includes. A placeholder is ``{{name}}``, with optional spaces inside the
braces, where a name is a letter or underscore followed by up to 63 letters, digits or
underscores.

Rendering is a single pass. A value containing ``{{other}}`` is inserted as is and never
expanded, so user input passed as a variable cannot reach other variables. The variables
given must match the template's exactly: a missing one or an unknown extra one is an
error, not a silent blank.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]{0,63})\s*\}\}")
ROLES = frozenset({"system", "developer", "user", "assistant"})
MAX_MESSAGES = 100
MAX_TEXT = 200_000  # characters per message template

type Value = str | int | float | bool


class TemplateError(ValueError):
    """A template that cannot be stored (bad shape, undeclared variables)."""


class RenderError(ValueError):
    """Variables that do not fit the template: the client's mistake, a 400."""

    def __init__(self, message: str, *, missing: list[str], extra: list[str]) -> None:
        super().__init__(message)
        self.missing = missing
        self.extra = extra


@dataclass(frozen=True, slots=True)
class Template:
    messages: tuple[tuple[str, str], ...]  # (role, content)
    variables: tuple[str, ...]  # sorted

    def to_json(self) -> list[dict[str, str]]:
        return [{"role": role, "content": content} for role, content in self.messages]


def variables_in(text: str) -> set[str]:
    return set(PLACEHOLDER.findall(text))


def parse_template(messages: Any, declared: list[str] | None = None) -> Template:
    """Validate a list of ``{role, content}`` messages. ``declared``, if given, must name
    exactly the template's variables (a typo in a placeholder is caught at save time)."""
    if not isinstance(messages, list) or not messages:
        raise TemplateError("a prompt is a non-empty list of messages")
    if len(messages) > MAX_MESSAGES:
        raise TemplateError(f"at most {MAX_MESSAGES} messages")
    parsed: list[tuple[str, str]] = []
    found: set[str] = set()
    for i, message in enumerate(messages):
        if not isinstance(message, Mapping) or set(message) != {"role", "content"}:
            raise TemplateError(f"messages[{i}] must have exactly 'role' and 'content'")
        role, content = message["role"], message["content"]
        if role not in ROLES:
            raise TemplateError(f"messages[{i}].role must be one of {', '.join(sorted(ROLES))}")
        if not isinstance(content, str) or not content:
            raise TemplateError(f"messages[{i}].content must be a non-empty string")
        if len(content) > MAX_TEXT:
            raise TemplateError(f"messages[{i}].content is longer than {MAX_TEXT} characters")
        parsed.append((role, content))
        found |= variables_in(content)
    if declared is not None and set(declared) != found:
        undeclared = sorted(found - set(declared))
        unused = sorted(set(declared) - found)
        parts = []
        if undeclared:
            parts.append(f"used but not declared: {', '.join(undeclared)}")
        if unused:
            parts.append(f"declared but not used: {', '.join(unused)}")
        raise TemplateError("variables do not match the template (" + "; ".join(parts) + ")")
    return Template(tuple(parsed), tuple(sorted(found)))


def render(template: Template, values: Mapping[str, Any]) -> list[dict[str, str]]:
    """The template's messages with every placeholder replaced, in one pass."""
    missing = sorted(set(template.variables) - set(values))
    extra = sorted(set(values) - set(template.variables))
    if missing or extra:
        parts = []
        if missing:
            parts.append(f"missing: {', '.join(missing)}")
        if extra:
            parts.append(f"unknown: {', '.join(extra)}")
        raise RenderError(
            "prompt variables do not match (" + "; ".join(parts) + ")",
            missing=missing,
            extra=extra,
        )
    text: dict[str, str] = {}
    for name, value in values.items():
        if isinstance(value, bool):
            text[name] = "true" if value else "false"
        elif isinstance(value, str | int | float):
            text[name] = str(value)
        else:
            raise RenderError(
                f"variable '{name}' must be a string, number or boolean",
                missing=[],
                extra=[],
            )
    return [
        {"role": role, "content": PLACEHOLDER.sub(lambda m: text[m.group(1)], content)}
        for role, content in template.messages
    ]
