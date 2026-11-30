"""What a cache entry holds, and how it is replayed.

An entry is the complete answer (text or tool calls, finish reason), the usage the
provider reported, the cost of the original call, the routing target and model that
produced it, and when. It is stored as zstd-compressed JSON.

Replay turns an entry back into normalized stream events, so a hit goes through the
same ``ChunkEncoder`` (streaming) or ``Aggregator`` (non-streaming) as an upstream
answer and looks the same to the client: one content chunk, the tool calls, the finish
chunk and, if the client asked for it, the usage chunk. There is no artificial delay.
"""

import time
from compression import zstd
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import orjson

from switchboard.routing.config import CachePolicy
from switchboard.schemas.encode import Aggregator
from switchboard.schemas.events import (
    Finish,
    FinishReason,
    MessageStart,
    StreamEvent,
    TextDelta,
    ToolCallArgsDelta,
    ToolCallStart,
    Usage,
)

ENTRY_VERSION = 1


class EntryError(ValueError):
    """A stored value that cannot be read (corrupt, or written by another version)."""


@dataclass(frozen=True, slots=True)
class CachedAnswer:
    model: str  # the routing target that served it ("provider/model")
    served_model: str  # the model name the response reported
    text: str | None
    tool_calls: tuple[tuple[str, str, str], ...]  # (id, name, JSON arguments)
    finish_reason: FinishReason
    usage: Usage | None
    cost_usd: Decimal  # what the original call cost: a hit saves this much
    created_at: float  # Unix time

    def age(self, now: float | None = None) -> float:
        return max(0.0, (time.time() if now is None else now) - self.created_at)

    def events(self) -> list[StreamEvent]:
        events: list[StreamEvent] = [MessageStart(None, self.served_model)]
        if self.text:
            events.append(TextDelta(self.text))
        for index, (call_id, name, arguments) in enumerate(self.tool_calls):
            events.append(ToolCallStart(index, call_id, name))
            if arguments:
                events.append(ToolCallArgsDelta(index, arguments))
        events.append(Finish(self.finish_reason))
        if self.usage is not None:
            events.append(self.usage)
        return events

    def to_bytes(self) -> bytes:
        body: dict[str, Any] = {
            "v": ENTRY_VERSION,
            "model": self.model,
            "served_model": self.served_model,
            "text": self.text,
            "tool_calls": [list(call) for call in self.tool_calls],
            "finish_reason": self.finish_reason.value,
            "usage": _usage_dict(self.usage),
            "cost_usd": str(self.cost_usd),
            "created_at": self.created_at,
        }
        return zstd.compress(orjson.dumps(body))

    @classmethod
    def from_bytes(cls, data: bytes) -> CachedAnswer:
        try:
            body = orjson.loads(zstd.decompress(data))
            if body.get("v") != ENTRY_VERSION:
                raise EntryError(f"entry version {body.get('v')!r}")
            usage = body["usage"]
            return cls(
                model=str(body["model"]),
                served_model=str(body["served_model"]),
                text=body["text"],
                tool_calls=tuple((str(i), str(n), str(a)) for i, n, a in body["tool_calls"]),
                finish_reason=FinishReason(body["finish_reason"]),
                usage=Usage(**usage) if usage is not None else None,
                cost_usd=Decimal(body["cost_usd"]),
                created_at=float(body["created_at"]),
            )
        except EntryError:
            raise
        except (zstd.ZstdError, orjson.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise EntryError(f"unreadable cache entry: {type(exc).__name__}: {exc}") from None


def answer_to_cache(
    aggregator: Aggregator, *, model: str, cost_usd: Decimal, policy: CachePolicy
) -> CachedAnswer | None:
    """The entry for a finished answer, or None if it must not be cached.

    Only complete answers are cached: ``finish_reason`` ``stop``, or ``tool_calls``
    when the route sets ``cache_tool_calls``. Truncated answers (``length``),
    content-filtered ones, refusals and empty answers never are.
    """
    finish = aggregator.finish_reason
    if aggregator.refusal or finish is None:
        return None
    if finish is FinishReason.TOOL_CALLS:
        if not (policy.cache_tool_calls and aggregator.tool_calls):
            return None
    elif finish is not FinishReason.STOP:
        return None
    text = aggregator.text
    if not text and not aggregator.tool_calls:
        return None
    return CachedAnswer(
        model=model,
        served_model=aggregator.model,
        text=text,
        tool_calls=tuple(aggregator.tool_calls),
        finish_reason=finish,
        usage=aggregator.usage,
        cost_usd=cost_usd,
        created_at=time.time(),
    )


def _usage_dict(usage: Usage | None) -> dict[str, int] | None:
    if usage is None:
        return None
    return {
        "input": usage.input,
        "cache_read": usage.cache_read,
        "cache_write_5m": usage.cache_write_5m,
        "cache_write_1h": usage.cache_write_1h,
        "output": usage.output,
        "reasoning": usage.reasoning,
    }
