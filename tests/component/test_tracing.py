"""Tracing (PLAN.md §10): the spans of one request, through real sockets.

The SDK tracer provider is global and can be set once per process, so this module
installs one with an in-memory exporter and every test reads the spans of its own
trace. Tracing is otherwise off in tests, as in any gateway without an OTLP endpoint.
"""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode
from prometheus_client import REGISTRY
from prometheus_client.openmetrics.exposition import generate_latest

from tests.component.conftest import Stack, StackFactory

FAST = {"ttft_ms": 0, "interval_ms": 0, "chunks": 4}
MODELS = "  fake/fake-backup:\n    upstream_model: fake-backup\n"
ALIASES = """\
  failover:
    targets: [{ model: fake/fake-chat }]
    fallbacks: [fake/fake-backup]
  retried:
    targets: [{ model: fake/fake-chat }]
"""
_EXPORTER = InMemorySpanExporter()


@pytest.fixture(scope="module", autouse=True)
def _tracer_provider() -> Iterator[None]:
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    provider.add_span_processor(SimpleSpanProcessor(_EXPORTER))
    yield
    _EXPORTER.shutdown()  # later modules still record spans, but nothing keeps them


@pytest.fixture
def spans() -> InMemorySpanExporter:
    _EXPORTER.clear()
    return _EXPORTER


@pytest.fixture
async def stack(make_stack: StackFactory) -> Any:
    async with make_stack(models=MODELS, aliases=ALIASES) as running:
        yield running


def trace_of(exporter: InMemorySpanExporter, request_id: str) -> list[ReadableSpan]:
    """Every span in the trace whose server span carries this request id."""
    finished = exporter.get_finished_spans()
    root = next(
        s for s in finished if (s.attributes or {}).get("switchboard.request_id") == request_id
    )
    assert root.context is not None
    return [
        s for s in finished if s.context is not None and s.context.trace_id == root.context.trace_id
    ]


def by_name(spans: list[ReadableSpan], name: str) -> list[ReadableSpan]:
    return [s for s in spans if s.name == name]


async def settled() -> None:
    await asyncio.sleep(0.05)  # spans end in the response's finally blocks


@pytest.mark.parametrize("stream", [False, True])
async def test_a_failover_request_has_every_span(
    stack: Stack, spans: InMemorySpanExporter, stream: bool
) -> None:
    fault = {**FAST, "fault": "status", "status": 503, "fault_models": ["fake-chat"]}
    async with stack.http() as http:
        response = await http.post(
            "/v1/chat/completions",
            json={
                "model": "failover",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": stream,
                "fake": fault,
            },
        )
    assert response.status_code == 200
    await settled()
    found = trace_of(spans, response.headers["x-request-id"])

    (root,) = [s for s in found if s.kind is SpanKind.SERVER]
    assert root.name == "POST /v1/chat/completions"
    attributes = root.attributes or {}
    assert attributes["http.response.status_code"] == 200
    assert attributes["switchboard.alias"] == "failover"
    assert attributes["switchboard.model"] == "fake/fake-backup"
    for name in ("auth", "route", "admission", "stream", "settle"):
        (child,) = by_name(found, name)
        assert child.parent is not None
        assert root.context is not None
        assert child.parent.span_id == root.context.span_id, name

    attempts = [s for s in found if s.kind is SpanKind.CLIENT]
    names = [s.name for s in sorted(attempts, key=lambda s: s.start_time or 0)]
    # the primary is retried once (max_attempts 2), then the fallback serves
    assert names == ["chat fake-chat", "chat fake-chat", "chat fake-backup"]
    first, retry, served = sorted(attempts, key=lambda s: s.start_time or 0)
    for failed in (first, retry):
        assert failed.status.status_code is StatusCode.ERROR
        assert (failed.attributes or {})["error.type"] == "overloaded"
        assert (failed.attributes or {})["http.response.status_code"] == 503
    assert (retry.attributes or {})["switchboard.retry"] is True
    assert "switchboard.retry" not in (first.attributes or {})
    served_attributes = served.attributes or {}
    assert served.status.status_code is StatusCode.UNSET
    assert served_attributes["gen_ai.operation.name"] == "chat"
    assert served_attributes["gen_ai.provider.name"] == "fake"
    assert served_attributes["gen_ai.request.model"] == "fake-backup"
    assert served_attributes["gen_ai.usage.output_tokens"] == 4
    assert served_attributes["gen_ai.response.finish_reasons"] == ("stop",)
    assert [e.name for e in served.events] == ["first_token"]

    (event,) = stack.usage.events
    assert root.context is not None
    assert event.trace_id == format(root.context.trace_id, "032x")


async def test_an_incoming_traceparent_is_continued(
    stack: Stack, spans: InMemorySpanExporter
) -> None:
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    traceparent = f"00-{trace_id}-00f067aa0ba902b7-01"
    async with stack.http(headers={"traceparent": traceparent}) as http:
        response = await http.post(
            "/v1/chat/completions",
            json={"model": "fake", "messages": [{"role": "user", "content": "hi"}], "fake": FAST},
        )
    await settled()
    found = trace_of(spans, response.headers["x-request-id"])
    assert all(
        s.context is not None and format(s.context.trace_id, "032x") == trace_id for s in found
    )
    assert stack.usage.events[0].trace_id == trace_id


async def test_spans_never_carry_prompt_or_answer_text(
    stack: Stack, spans: InMemorySpanExporter
) -> None:
    secret = "my-very-private-prompt-text"
    async with stack.http() as http:
        response = await http.post(
            "/v1/chat/completions",
            json={"model": "fake", "messages": [{"role": "user", "content": secret}], "fake": FAST},
        )
    await settled()
    for span in trace_of(spans, response.headers["x-request-id"]):
        values = [str(v) for v in (span.attributes or {}).values()]
        values += [str(v) for e in span.events for v in (e.attributes or {}).values()]
        assert not any(secret in v or "lorem" in v for v in values), span.name


async def test_histograms_carry_trace_exemplars(stack: Stack, spans: InMemorySpanExporter) -> None:
    async with stack.http() as http:
        response = await http.post(
            "/v1/chat/completions",
            json={"model": "fake", "messages": [{"role": "user", "content": "hi"}], "fake": FAST},
        )
    await settled()
    (root,) = [
        s for s in trace_of(spans, response.headers["x-request-id"]) if s.kind is SpanKind.SERVER
    ]
    assert root.context is not None
    exposition = generate_latest(REGISTRY).decode()  # type: ignore[no-untyped-call]
    assert f'trace_id="{format(root.context.trace_id, "032x")}"' in exposition


async def test_health_checks_are_not_traced(stack: Stack, spans: InMemorySpanExporter) -> None:
    async with stack.http() as http:
        assert (await http.get("/health")).status_code == 200
    await settled()
    assert not [s for s in spans.get_finished_spans() if s.name.endswith("/health")]
