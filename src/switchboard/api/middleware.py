"""Outermost ASGI middleware: request ids, the request span, log context and the access log.

Written as plain ASGI rather than Starlette's ``BaseHTTPMiddleware``, which buffers
and adds per-request overhead to streaming responses. It wraps the whole FastAPI app,
including Starlette's error middleware, so even a 500 carries ``x-request-id``.

It puts these in the ASGI scope state for handlers:

* ``received_at``: ``time.perf_counter()`` when the request arrived, the start of
  every gateway latency measurement.
* ``log``: a dict that handlers fill with request fields (route, tokens, outcome).
  They are written on the single ``http.request`` line, so each request logs once,
  and copied onto the request span.
* ``trace_id``: when the request is traced and sampled (``observability.tracing``).

The request span covers the whole response, streams included: the ASGI call returns
only when the last byte is sent. An incoming W3C ``traceparent`` is honoured. Health
checks are neither traced nor logged unless they fail.
"""

import re
import time
import uuid

import structlog
from opentelemetry import propagate
from opentelemetry.trace import Span, SpanKind, Status, StatusCode
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from switchboard.observability.tracing import TRACER, sampled_trace_id

REQUEST_ID_HEADER = b"x-request-id"
_VALID_REQUEST_ID = re.compile(rb"^[A-Za-z0-9._:-]{1,128}$")
_QUIET_PATHS = frozenset({"/health", "/ready"})
_TRACE_HEADERS = frozenset({b"traceparent", b"tracestate"})
# Log fields copied onto the request span when the request ends.
_SPAN_FIELDS = {
    "alias": "switchboard.alias",
    "rule": "switchboard.rule",
    "provider": "gen_ai.provider.name",
    "model": "switchboard.model",
    "outcome": "switchboard.outcome",
    "cache": "switchboard.cache",
    "attempts": "switchboard.attempts",
    "stream": "switchboard.stream",
    "team": "switchboard.team",
    "cost_usd": "switchboard.cost_usd",
}

_log = structlog.get_logger("switchboard.http")


def incoming_request_id(scope: Scope) -> str | None:
    """Return the client's ``X-Request-ID`` if it is safe to reuse, else None."""
    for name, value in scope.get("headers", ()):
        if name == REQUEST_ID_HEADER:
            return value.decode("ascii") if _VALID_REQUEST_ID.match(value) else None
    return None


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp, *, quiet_paths: frozenset[str] = _QUIET_PATHS) -> None:
        self.app = app
        self._quiet_paths = quiet_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["path"] in self._quiet_paths:
            await _Request(self.app, scope).run(receive, send, quiet=True)
            return
        carrier = {
            name.decode("latin-1"): value.decode("latin-1")
            for name, value in scope.get("headers", ())
            if name in _TRACE_HEADERS
        }
        with TRACER.start_as_current_span(
            f"{scope['method']} {scope['path']}",
            context=propagate.extract(carrier) if carrier else None,
            kind=SpanKind.SERVER,
            attributes={"http.request.method": scope["method"], "url.path": scope["path"]},
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            request = _Request(self.app, scope, span)
            try:
                await request.run(receive, send, quiet=False)
            finally:
                request.annotate()


class _Request:
    def __init__(self, app: ASGIApp, scope: Scope, span: Span | None = None) -> None:
        self.app = app
        self.scope = scope
        self.span = span
        self.start = time.perf_counter()
        self.request_id = incoming_request_id(scope) or str(uuid.uuid7())
        self.trace_id = sampled_trace_id(span) if span is not None else None
        self.log_fields: dict[str, object] = {}
        self.status = 500
        state = scope.setdefault("state", {})
        state.update(request_id=self.request_id, received_at=self.start, log=self.log_fields)
        if self.trace_id is not None:
            state["trace_id"] = self.trace_id
        if span is not None and span.is_recording():
            span.set_attribute("switchboard.request_id", self.request_id)

    async def run(self, receive: Receive, send: Send, *, quiet: bool) -> None:
        header = (REQUEST_ID_HEADER, self.request_id.encode("ascii"))
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                self.status = message["status"]
                message = {**message, "headers": [*message.get("headers", ()), header]}
            await send(message)

        context: dict[str, object] = {"request_id": self.request_id}
        if self.trace_id is not None:
            context["trace_id"] = self.trace_id
        with structlog.contextvars.bound_contextvars(**context):
            try:
                await self.app(self.scope, receive, send_with_request_id)
            except Exception:
                if not response_started:
                    raise
                # Starlette already sent the 500 and re-raised so the server can log it.
                # Log it here instead, while the request id is still bound.
                _log.exception("http.unhandled_exception", path=self.scope["path"])
            finally:
                if not quiet or self.status >= 500:
                    fields: dict[str, object] = {
                        "method": self.scope["method"],
                        "path": self.scope["path"],
                        "status": self.status,
                        "duration_ms": round((time.perf_counter() - self.start) * 1000, 2),
                    }
                    fields.update(self.log_fields)  # handlers know more (e.g. 499)
                    _log.info("http.request", **fields)

    def annotate(self) -> None:
        """Copy the outcome onto the request span."""
        span = self.span
        if span is None or not span.is_recording():
            return
        status = self.log_fields.get("status", self.status)
        if isinstance(status, int):
            span.set_attribute("http.response.status_code", status)
            if status >= 500:
                span.set_status(Status(StatusCode.ERROR))
        for field, attribute in _SPAN_FIELDS.items():
            value = self.log_fields.get(field)
            if isinstance(value, str | bool | int | float):
                span.set_attribute(attribute, value)
