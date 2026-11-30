"""The guardrail protocol, and how the gateway applies guardrails (PLAN.md §12).

A guardrail is a class named by dotted path in ``routing.yaml`` and built once per config
version with its ``config`` mapping. It can act at two points:

* **The request,** before the cache key is computed and before anything is sent
  upstream: ``check_request`` returns the request, a rewritten request (redaction) or a
  ``Block``. A block is a 400 that names the guardrail; the provider is never called.
* **The response text,** as it streams: ``response_filter`` returns a fresh
  ``ResponseFilter`` per request, or None. The gateway feeds it every text delta and
  forwards what it returns; at the end it calls ``flush`` for whatever it held back. A
  filter may hold text back to see matches that span chunks. Non-streaming requests go
  through the same filter, so both paths behave the same.

A ``Block`` from a response filter ends the answer early with ``finish_reason:
"content_filter"``, the OpenAI way to say the output was filtered. Text already sent to
a streaming client stays sent.

``check_request`` is async (it may call another service); ``feed`` and ``flush`` are
synchronous and run per chunk, so they must be fast.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from switchboard.observability.metrics import GUARDRAIL_ACTIONS
from switchboard.schemas.chat import ChatRequest
from switchboard.schemas.events import Finish, FinishReason, StreamEvent, TextDelta


@dataclass(frozen=True, slots=True)
class Block:
    reason: str


@dataclass(frozen=True, slots=True)
class RequestContext:
    request_id: str
    team: str
    key: str
    route: str


@runtime_checkable
class ResponseFilter(Protocol):
    def feed(self, text: str) -> str | Block: ...

    def flush(self) -> str | Block: ...


@runtime_checkable
class Guardrail(Protocol):
    name: str

    async def check_request(
        self, request: ChatRequest, ctx: RequestContext
    ) -> ChatRequest | Block: ...

    def response_filter(self, ctx: RequestContext) -> ResponseFilter | None: ...


class GuardrailBlockedError(Exception):
    def __init__(self, guardrail: str, reason: str) -> None:
        super().__init__(f"Request blocked by guardrail '{guardrail}': {reason}")
        self.guardrail = guardrail
        self.reason = reason


async def check_request(
    guardrails: Sequence[Guardrail], request: ChatRequest, ctx: RequestContext
) -> ChatRequest:
    """Run every guardrail in order; each sees the previous one's output."""
    for guardrail in guardrails:
        result = await guardrail.check_request(request, ctx)
        if isinstance(result, Block):
            GUARDRAIL_ACTIONS.labels(guardrail.name, "request", "blocked").inc()
            raise GuardrailBlockedError(guardrail.name, result.reason)
        if result is not request:
            GUARDRAIL_ACTIONS.labels(guardrail.name, "request", "rewritten").inc()
        request = result
    return request


class ResponseGuard:
    """Applies a request's response filters to its stream of normalized events.

    Filters are chained: each sees what the previous one let through. On ``Finish`` the
    chain is flushed in order, and what one filter flushes still passes through the
    filters after it.
    """

    def __init__(self, filters: Sequence[tuple[str, ResponseFilter]]) -> None:
        self._filters = filters
        self.blocked_by: str | None = None

    @classmethod
    def for_request(
        cls, guardrails: Sequence[Guardrail], ctx: RequestContext
    ) -> ResponseGuard | None:
        filters = [(g.name, f) for g in guardrails if (f := g.response_filter(ctx)) is not None]
        return cls(filters) if filters else None

    def apply(self, event: StreamEvent) -> Iterable[StreamEvent]:
        if self.blocked_by is not None:
            return ()
        if isinstance(event, TextDelta):
            text = self._feed(event.text)
            if text is None:
                return (Finish(FinishReason.CONTENT_FILTER),)
            return (TextDelta(text),) if text else ()
        if isinstance(event, Finish):
            tail = self._flush()
            if tail is None:
                return (Finish(FinishReason.CONTENT_FILTER),)
            return (TextDelta(tail), event) if tail else (event,)
        return (event,)

    def _feed(self, text: str) -> str | None:
        for name, response_filter in self._filters:
            out = response_filter.feed(text) if text else ""
            if isinstance(out, Block):
                self._block(name)
                return None
            text = out
        return text

    def _flush(self) -> str | None:
        carry = ""
        for name, response_filter in self._filters:
            fed = response_filter.feed(carry) if carry else ""
            if isinstance(fed, Block):
                self._block(name)
                return None
            tail = response_filter.flush()
            if isinstance(tail, Block):
                self._block(name)
                return None
            carry = fed + tail
        return carry

    def _block(self, name: str) -> None:
        self.blocked_by = name
        GUARDRAIL_ACTIONS.labels(name, "response", "blocked").inc()
