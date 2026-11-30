"""Cache keys: which requests count as the same request (PLAN.md §6).

A request is reduced to a canonical form before hashing:

* **Transport-only fields are dropped:** ``model`` (the primary target is keyed
  instead), ``stream``, ``stream_options``, ``user`` and OpenAI's other per-caller or
  billing fields (``metadata``, ``store``, ``safety_identifier``, ``prompt_cache_key``,
  ``prompt_cache_retention``, ``service_tier``). None of them changes the answer.
* **Defaults are made explicit,** so leaving a parameter out and sending its default
  give the same key: ``temperature`` and ``top_p`` 1, penalties 0, the output limit
  (``max_completion_tokens``, the deprecated ``max_tokens``, else the primary target's
  default), and with tools ``tool_choice: "auto"`` and ``parallel_tool_calls: true``.
  Without tools, the tool settings are dropped. Numbers are compared as numbers
  (``1`` and ``1.0`` are equal).
* **Equivalent shapes are unified:** ``stop: "x"`` is ``["x"]``, a content list holding
  one text part is that text, ``response_format: {"type": "text"}`` is no format, and
  fields set to ``null`` are absent.

Everything else (every message, the tools, the response format, unknown fields such
as ``provider_options``) is kept, sorted by key, so any change that may change the
answer changes the key.

The exact key covers the canonical request, its scope and the primary target. The
**context fingerprint** used by the semantic cache covers the same, except the final
turn's content: two requests with the same fingerprint differ only in what the user
asked last.
"""

import hashlib
from dataclasses import dataclass
from typing import Any

import orjson

from switchboard.routing.config import CacheScope
from switchboard.routing.table import ModelTarget
from switchboard.schemas.chat import ChatRequest

KEY_VERSION = b"v1"  # bump to invalidate every entry when the canonical form changes

_DROPPED = frozenset(
    {
        "model",
        "stream",
        "stream_options",
        "user",
        "metadata",
        "store",
        "safety_identifier",
        "prompt_cache_key",
        "prompt_cache_retention",
        "service_tier",
        "max_tokens",
        "max_completion_tokens",
    }
)
_NUMERIC_DEFAULTS = {
    "temperature": 1.0,
    "top_p": 1.0,
    "presence_penalty": 0.0,
    "frequency_penalty": 0.0,
}
_TOOL_SETTINGS = ("tools", "tool_choice", "parallel_tool_calls")


def scope_id(scope: CacheScope, *, team_id: object, key_id: object) -> str:
    """The namespace a request's entries live in."""
    match scope:
        case CacheScope.TEAM:
            return f"t:{team_id}"
        case CacheScope.KEY:
            return f"k:{key_id}"
        case CacheScope.GLOBAL:
            return "g"


@dataclass(frozen=True, slots=True)
class CacheKeys:
    exact: str  # hex SHA-256, for the Redis key
    context: bytes  # SHA-256 of everything but the final turn's content (semantic cache)


def cache_keys(chat: ChatRequest, scope: str, target: ModelTarget) -> CacheKeys:
    canonical = canonical_request(chat, target)
    exact = _digest(b"exact", scope, target.name, canonical).hex()
    messages = canonical["messages"]
    last = messages[-1]
    context = {
        **canonical,
        "messages": [*messages[:-1], {k: last[k] for k in last if k != "content"}],
    }
    return CacheKeys(exact, _digest(b"context", scope, target.name, context))


def canonical_request(chat: ChatRequest, target: ModelTarget) -> dict[str, Any]:
    raw = chat.to_upstream_dict()
    out: dict[str, Any] = {k: v for k, v in raw.items() if k not in _DROPPED and v is not None}
    out["messages"] = [_canonical_message(m) for m in raw["messages"]]
    for name, default in _NUMERIC_DEFAULTS.items():
        out[name] = float(out.get(name, default))
    out["max_output_tokens"] = chat.output_limit or target.defaults.max_tokens
    if out.get("tools"):
        out.setdefault("tool_choice", "auto")
        out.setdefault("parallel_tool_calls", True)
    else:
        for name in _TOOL_SETTINGS:
            out.pop(name, None)
    stop = out.pop("stop", None)
    if isinstance(stop, str):
        stop = [stop]
    if stop:
        out["stop"] = stop
    if out.get("response_format") == {"type": "text"}:
        del out["response_format"]
    return out


def final_user_text(chat: ChatRequest) -> str | None:
    """The final turn's text, for the semantic cache; None if that turn is not a user
    turn made only of text (images and tool results are never matched by meaning)."""
    last = chat.messages[-1]
    if last.role != "user":
        return None
    content = last.content
    if isinstance(content, str):
        return content or None
    if not content or any(part.get("type") != "text" for part in content):
        return None
    text = "\n".join(str(part.get("text") or "") for part in content)
    return text or None


def _canonical_message(message: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in message.items() if v is not None}
    content = out.get("content")
    if (
        isinstance(content, list)
        and len(content) == 1
        and isinstance(content[0], dict)
        and content[0].get("type") == "text"
        and set(content[0]) == {"type", "text"}
    ):
        out["content"] = content[0]["text"]
    return out


def _digest(kind: bytes, scope: str, target: str, body: dict[str, Any]) -> bytes:
    h = hashlib.sha256(KEY_VERSION + b"\0" + kind + b"\0")
    h.update(scope.encode() + b"\0" + target.encode() + b"\0")
    h.update(orjson.dumps(body, option=orjson.OPT_SORT_KEYS))
    return h.digest()
