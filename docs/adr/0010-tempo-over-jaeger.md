# 0010: Grafana Tempo for traces, over Jaeger

- **Status:** accepted
- **Date:** 2026-11-30

## Context

The gateway exports OpenTelemetry traces (PLAN.md §10). The trace backend has to:

- accept OTLP;
- run as one container in the local stack;
- let someone go from a latency spike, a ledger row or a log line to the trace of that
  request.

Grafana already hosts the dashboards and reads Prometheus and the Postgres ledger.

## Decision

Grafana Tempo (single binary, local storage; `deploy/tempo/tempo.yaml`):

- **Exporter.** The gateway exports OTLP over HTTP (`opentelemetry-exporter-otlp-proto-http`),
  which avoids the gRPC dependency, with a batch span processor and parent-based ratio
  sampling.
- **Exemplars.** Histograms carry the trace id as a Prometheus exemplar. Prometheus
  stores exemplars, and the Grafana Prometheus datasource maps the `trace_id` exemplar
  label to the Tempo datasource, so a diamond on a latency panel opens the trace.
- **Links from rows.** The ledger stores `trace_id`. The cost dashboard's table links
  it to Tempo, and so does the admin UI's Usage page.

## Consequences

- **One UI.** Metrics, traces and the ledger sit in one place, linked both ways with no
  extra glue. Jaeger would add a second UI, and its links to metrics are weaker.
- **Storage.** Tempo's local storage is fine for a single machine. A production
  deployment would point it at object storage, which is a Tempo config change, not a
  gateway change.
- **Revisit if** a deployment already runs Jaeger or another OTLP backend. The gateway
  only speaks OTLP, so switching is a matter of setting `SWITCHBOARD_OTLP_ENDPOINT`.
