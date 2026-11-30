# Observability

Switchboard has three linked views of every request:

- **Metrics:** Prometheus, served on `:9100`.
- **Traces:** OpenTelemetry spans, sent to Tempo.
- **Ledger rows:** in `usage_events`.

A sampled request's trace id appears in all of them, so a latency spike, a log line or
a ledger row each lead to the same trace. Grafana is provisioned from
`deploy/grafana/` with four dashboards, three datasources and ten alert rules.

| Where | Local stack |
|---|---|
| Grafana | <http://127.0.0.1:7300> (`GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD` in `.env`) |
| Prometheus | <http://127.0.0.1:7090> |
| Tempo query API | <http://127.0.0.1:7320> |
| Admin UI (usage with trace links) | <http://127.0.0.1:7081> |

## Tracing

Tracing is off unless `SWITCHBOARD_OTLP_ENDPOINT` is set, for example
`http://tempo:4318` (OTLP over HTTP; no gRPC dependency). When it is off, the
OpenTelemetry API hands out non-recording spans, which cost almost nothing.

| Setting | Default | Meaning |
|---|---|---|
| `SWITCHBOARD_OTLP_ENDPOINT` | unset | OTLP/HTTP base URL. `/v1/traces` is appended. |
| `SWITCHBOARD_TRACE_SAMPLE_RATIO` | `0.1` | Share of requests traced. The local stack uses `1.0`. |

- **Sampling.** Sampling is parent-based: a request with a W3C `traceparent` header
  continues the caller's trace and follows its sampling decision.
- **Export.** Spans are exported in batches, never on the request path. Shutdown
  flushes what is queued.
- **No double tracing.** FastAPI's built-in OpenTelemetry is turned off. The gateway's
  middleware owns the request span, and nothing is configured from `OTEL_*` variables
  behind its back.

### Spans of a chat request

```text
POST /v1/chat/completions        server span: the whole response, streams included
├── auth                         key lookup
├── route                        rules and A/B → switchboard.route, switchboard.rule
├── admission                    rate limits and budget reservation
├── cache.lookup                 switchboard.cache, switchboard.cache.similarity
│   └── embeddings <model>       the semantic cache's embedding call, if any
├── chat <upstream model>        one client span per upstream attempt
├── chat <upstream model>        … a retry (switchboard.retry=true) or a fallback
├── stream                       after the commit point: forwarding the response
└── settle                       pricing, budget settlement, the ledger row
```

**Attempt spans** follow the OpenTelemetry GenAI semantic conventions:

- `gen_ai.operation.name`, `gen_ai.provider.name` and `gen_ai.request.model` are set
  on every attempt.
- `gen_ai.response.model`, `gen_ai.response.finish_reasons`,
  `gen_ai.usage.input_tokens` and `gen_ai.usage.output_tokens` are set on the attempt
  that served the request.
- A failed attempt has error status, `error.type` (the failure kind, for example
  `overloaded`) and `http.response.status_code`.
- The `first_token` event marks the commit point.
- A circuit breaker that skips a candidate adds a `circuit_open` event to the request
  span.
- Hedged attempts carry `switchboard.hedge=true`. The loser ends with
  `switchboard.outcome=cancelled`.

The **request span** also gets the outcome: `http.response.status_code`, alias, rule,
provider, model, cache status, attempt count, stream flag and cost.

**Never recorded:** prompt and response content are never span attributes or events.
`tests/component/test_tracing.py` checks this.

### Finding a request's trace

- **Logs:** every request's `http.request` log line has `trace_id` when it was sampled.
- **Ledger:** `usage_events.trace_id`. The admin UI's Usage page links each recent
  request to its trace in Grafana Explore.
- **Metrics:** the latency histograms (`switchboard_request_duration_seconds`,
  `switchboard_ttft_seconds`, `switchboard_gateway_overhead_seconds`,
  `switchboard_cache_hit_duration_seconds`) carry the trace id as an exemplar.
  Prometheus stores exemplars (`--enable-feature=exemplar-storage`), and Grafana shows
  them as diamonds that open the trace.
- **Grafana:** the cost dashboard's *Recent requests* table links each trace id to
  Tempo.

## Dashboards

`scripts/grafana_dashboards.py` writes the dashboards, and `make dashboards` commits its
output to `deploy/grafana/dashboards/`. Edit the script, not the JSON: CI fails if the
two disagree. CI also checks that every `switchboard_*` metric a panel or alert names is
one the gateway exports. The integration suite runs every panel query through Grafana's
query API against the live stack.

| Dashboard | Shows |
|---|---|
| **Switchboard: overview** | Requests/s, 5xx rate, latency and TTFT percentiles (with exemplars), cache hit rate, in-flight requests; by alias, outcome, HTTP status and cache status |
| **Switchboard: cost and budgets** | Spend/hour by team and model, tokens by type, cache savings, budget utilization per team, rate-limit rejections; from the ledger, spend this month by team and the recent requests with trace links |
| **Switchboard: reliability** | Breaker states over time, attempts by outcome, upstream error ratio per model, fallbacks (from → to, reason), retries and retry-budget exhaustion, breaker transitions, hedges |
| **Switchboard: gateway internals** | Overhead p50/p99 (target: p99 ≤ 25 ms pre-upstream), in-flight streams per replica, the usage writer (written, dropped, failed, queue depth), degraded subsystems, cache lookups and hit latency, config reloads, auth failures, process memory, CPU and file descriptors |

The cost dashboard's ledger panels use the **Ledger** datasource, which is Postgres.
In the local stack it connects with the application's own role. A production
deployment should give Grafana a read-only role instead (Phase 8, `docs/DEPLOY.md`).

## Alert rules

The alert rules are provisioned as Grafana-managed rules from
`deploy/grafana/provisioning/alerting/rules.yaml`. They show under *Alerting* in
Grafana. Add a contact point there to receive them. The thresholds are starting points,
not measured ones.

| Rule | Fires when | Severity |
|---|---|---|
| Gateway replica down | no gateway target is up (also when there is no data) | critical |
| High 5xx rate | more than 5% of requests are 5xx for 5 minutes | critical |
| Circuit breaker open | any model's breaker is open for 1 minute | warning |
| Gateway overhead above target | pre-upstream overhead p99 is above 25 ms for 10 minutes | warning |
| Usage events dropped | any ledger row is dropped | critical |
| Usage queue backing up | more than 5,000 events are queued for 5 minutes | warning |
| Soft budget reached | a key or team crosses its soft budget (once per month each) | warning |
| Team near its hard budget | a team has spent more than 90% of its hard budget | warning |
| Running degraded | requests are served with Redis or Postgres degraded for 5 minutes | warning |
| Routing config reload failed | an edit to `routing.yaml` was rejected | warning |

## Metrics reference

The full list is in `src/switchboard/observability/metrics.py`. Labels stop at team,
never key, to keep cardinality bounded. Per-key detail is in the ledger.

- [ROUTING.md](ROUTING.md#observability) covers the reliability metrics.
- [ACCOUNTING.md](ACCOUNTING.md#metrics) covers cost, tokens and budgets.
- [CACHING.md](CACHING.md#metrics) covers the cache.
