"""Serving a chat completion from the cache (PLAN.md §2 step 8, §6).

The cached answer is replayed through the same encoder as an upstream answer:
streaming clients get SSE chunks (all at once, with no artificial delay),
non-streaming clients a ``chat.completion`` object. The response has a new completion
id and timestamp; the model, content, finish reason and usage are the original
answer's. Usage is reported as the provider reported it for the original call, so a
client sees the same body for the same request; what the gateway charged (nothing)
and saved are in the ledger.

Headers: ``x-switchboard-cache: HIT`` or ``SEMANTIC_HIT``, ``age`` (seconds since the
answer was produced), ``x-switchboard-provider`` and ``x-switchboard-model`` (what
produced it) and ``x-switchboard-attempts: 0``.
"""

import time
import uuid
from collections.abc import MutableMapping
from decimal import Decimal

import orjson
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from switchboard.accounting.ledger import RequestLedger, Served
from switchboard.cache import CachedAnswer, CacheLookup
from switchboard.guardrails.base import ResponseGuard
from switchboard.lifecycle import Lifecycle
from switchboard.observability.metrics import CACHE_HIT_DURATION, CACHE_SAVED, REQUESTS
from switchboard.observability.tracing import exemplar
from switchboard.routing.table import RoutePlan, RoutingTable
from switchboard.schemas.chat import ChatRequest
from switchboard.schemas.encode import Aggregator, ChunkEncoder

_SSE_HEADERS = [
    (b"content-type", b"text/event-stream; charset=utf-8"),
    (b"cache-control", b"no-cache"),
    (b"x-accel-buffering", b"no"),
]


class CachedResponder(Response):
    def __init__(
        self,
        *,
        chat: ChatRequest,
        plan: RoutePlan,
        table: RoutingTable,
        lookup: CacheLookup,
        lifecycle: Lifecycle,
        received_at: float,
        log_fields: MutableMapping[str, object],
        ledger: RequestLedger,
        guard: ResponseGuard | None = None,
    ) -> None:
        assert lookup.hit is not None  # noqa: S101 (only built for hits)
        self.background = None
        self.status_code = 200
        self._chat = chat
        self._plan = plan
        self._table = table
        self._lookup = lookup
        self._answer: CachedAnswer = lookup.hit
        self._lifecycle = lifecycle
        self._received_at = received_at
        self._log_fields = log_fields
        self._ledger = ledger
        self._guard = guard
        self._sent = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        with self._lifecycle.track():
            try:
                await self._send(send)
            finally:
                self._record()

    async def _send(self, send: Send) -> None:
        answer = self._answer
        completion_id = f"chatcmpl-{uuid.uuid7().hex}"
        created = int(time.time())
        events = answer.events()
        if self._guard is not None:  # answers cached under another guardrail config
            guard = self._guard
            events = [out for event in events for out in guard.apply(event)]
        upstream_model = answer.served_model
        if self._chat.stream:
            encoder = ChunkEncoder(
                completion_id=completion_id,
                created=created,
                model=upstream_model,
                include_usage=self._chat.include_usage,
            )
            body = b"".join(encoder.encode(event) for event in events) + encoder.end()
            headers = list(_SSE_HEADERS)
        else:
            aggregator = Aggregator(
                completion_id=completion_id, created=created, model=upstream_model
            )
            for event in events:
                aggregator.add(event)
            body = orjson.dumps(aggregator.result())
            headers = [(b"content-type", b"application/json")]
        headers += self._routing_headers()
        headers.append((b"content-length", str(len(body)).encode()))
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": body, "more_body": False})
        self._sent = True

    def _routing_headers(self) -> list[tuple[bytes, bytes]]:
        provider, _, _ = self._answer.model.partition("/")
        status = self._lookup.status
        raw = [
            (b"x-switchboard-cache", (status.header or "HIT").encode()),
            (b"age", str(int(self._answer.age())).encode()),
            (b"x-switchboard-provider", provider.encode()),
            (b"x-switchboard-model", self._answer.model.encode()),
            (b"x-switchboard-attempts", b"0"),
        ]
        raw += [(k.encode(), v.encode()) for k, v in self._ledger.rate_headers().items()]
        return raw

    def _record(self) -> None:
        answer, lookup = self._answer, self._lookup
        provider, _, _ = answer.model.partition("/")
        elapsed = time.perf_counter() - self._received_at
        status = 200 if self._sent else 499
        outcome = "success" if self._sent else "client_disconnect"
        labels = (self._plan.route_label, provider, answer.model)
        REQUESTS.labels(*labels, str(status), outcome, lookup.status.label).inc()
        saved = answer.cost_usd if self._sent else Decimal(0)
        if self._sent:
            CACHE_HIT_DURATION.labels(lookup.tier).observe(elapsed, exemplar())
            if saved:
                CACHE_SAVED.labels(self._ledger.key.team_name).inc(float(saved))
        cost = self._ledger.finish(
            Served(
                target=self._table.target(answer.model),
                outcome=outcome,
                http_status=status,
                cache_status=lookup.status.value,
                cached=True,
                saved_usd=saved,
                ttft_ms=elapsed * 1000 if self._chat.stream and self._sent else None,
            )
        )
        fields: dict[str, object] = {
            "status": status,
            "alias": self._plan.alias,
            "provider": provider,
            "model": answer.model,
            "stream": self._chat.stream,
            "outcome": outcome,
            "attempts": 0,
            "cache": lookup.status.value,
            "cache_age_s": int(answer.age()),
            "saved_usd": str(answer.cost_usd),
        }
        if lookup.similarity is not None:
            fields["similarity"] = round(lookup.similarity, 4)
        if self._plan.rule:
            fields["rule"] = self._plan.rule
        if cost.usd:
            fields["cost_usd"] = str(cost.usd)
        self._log_fields.update(fields)
