"""OpenTelemetry tracing (PLAN.md §10), exported over OTLP/HTTP to Tempo.

Off unless ``SWITCHBOARD_OTLP_ENDPOINT`` is set: the OpenTelemetry API then hands out
non-recording spans, which cost almost nothing. When on:

* the sampler is parent-based with a ratio (``SWITCHBOARD_TRACE_SAMPLE_RATIO``, 0.1 by
  default; the local stack uses 1.0), so an incoming ``traceparent`` decides for the
  whole request;
* spans go through a batch processor, never blocking a request.

Spans per chat request: the request (server span), ``auth``, ``route``, ``admission``,
``cache.lookup``, one client span per upstream attempt (``chat <model>``, with retry
and hedge attributes), ``stream`` (the response after the commit point) and
``settle``. Attributes follow the OpenTelemetry GenAI semantic conventions
(``gen_ai.*``); gateway-specific ones are ``switchboard.*``. Prompt and response
content is never recorded.

A sampled request's trace id is written to its log line, its ``usage_events`` row and,
as an exemplar, to the latency histograms, so Grafana can jump from a spike or a row to
the trace.
"""

from collections.abc import Mapping
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Span, SpanKind, Status, StatusCode

from switchboard import __version__

TRACER = trace.get_tracer("switchboard", __version__)
SERVICE_NAME = "switchboard-gateway"

type Attributes = Mapping[str, str | bool | int | float]


def configure_tracing(endpoint: str | None, sample_ratio: float, *, service: str) -> bool:
    """Install the SDK tracer provider if an endpoint is set; returns whether it did."""
    if not endpoint:
        return False
    # Imported here so a gateway without tracing never loads the SDK and exporter.
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # noqa: PLC0415
        OTLPSpanExporter,
    )
    from opentelemetry.sdk.resources import Resource  # noqa: PLC0415
    from opentelemetry.sdk.trace import TracerProvider  # noqa: PLC0415
    from opentelemetry.sdk.trace.export import BatchSpanProcessor  # noqa: PLC0415
    from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased  # noqa: PLC0415

    resource = Resource.create({"service.name": service, "service.version": __version__})
    provider = TracerProvider(
        resource=resource, sampler=ParentBased(TraceIdRatioBased(sample_ratio))
    )
    exporter = OTLPSpanExporter(endpoint=endpoint.rstrip("/") + "/v1/traces", timeout=5)
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    return True


def shutdown_tracing() -> None:
    """Flush and stop the exporter (a no-op when tracing is off)."""
    provider = trace.get_tracer_provider()
    shutdown = getattr(provider, "shutdown", None)
    if callable(shutdown):
        shutdown()


def sampled_trace_id(span: Span | None = None) -> str | None:
    """The current (or given) span's trace id as 32 hex digits, if it is being recorded."""
    span = span or trace.get_current_span()
    context = span.get_span_context()
    if not (context.is_valid and context.trace_flags.sampled):
        return None
    return format(context.trace_id, "032x")


def exemplar() -> dict[str, str] | None:
    """A Prometheus exemplar linking an observation to the current trace."""
    trace_id = sampled_trace_id()
    return {"trace_id": trace_id} if trace_id is not None else None


def start_attempt(
    operation: str, *, provider: str, model: str, upstream_model: str, attempt: int, **extra: Any
) -> Span:
    """A client span for one upstream attempt; ended by ``end_span``."""
    attributes: dict[str, Any] = {
        "gen_ai.operation.name": operation,
        "gen_ai.provider.name": provider,
        "gen_ai.request.model": upstream_model,
        "switchboard.model": model,
        "switchboard.attempt": attempt,
    }
    attributes.update({f"switchboard.{k}": v for k, v in extra.items() if v is not None})
    return TRACER.start_span(
        f"{operation} {upstream_model}", kind=SpanKind.CLIENT, attributes=attributes
    )


def fail_span(span: Span, error_type: str, message: str | None = None) -> None:
    if span.is_recording():
        span.set_attribute("error.type", error_type)
        span.set_status(Status(StatusCode.ERROR, message))


def end_span(span: Span | None, attributes: Attributes | None = None) -> None:
    """End a span once; later calls (and non-recording spans) are no-ops."""
    if span is None or not span.is_recording():
        return
    if attributes:
        span.set_attributes(attributes)
    span.end()
