"""Generate the Grafana dashboards in deploy/grafana/dashboards/ (PLAN.md §10).

The committed JSON is what Grafana provisions; this script is how it is written, so the
four dashboards share one style and every query is reviewable as code. Run
``make dashboards`` after editing, and commit both. ``--check`` (the unit tests) fails
if the committed files are stale.

Dashboards:

1. Overview: traffic, errors, latency, TTFT, cache hit rate.
2. Cost and budgets: spend by team and model, tokens, cache savings, budget utilization,
   limits; the ledger's recent requests with links to their traces.
3. Reliability: attempts, fallbacks, retries, breaker states, hedges.
4. Gateway internals: overhead, in-flight streams, the usage queue, reloads, process.
"""

import argparse
import sys
from pathlib import Path
from typing import Any

import orjson

OUT = Path(__file__).resolve().parents[1] / "deploy" / "grafana" / "dashboards"
PROM = {"type": "prometheus", "uid": "prometheus"}
PG = {"type": "grafana-postgresql-datasource", "uid": "postgres"}
JOB = 'job="switchboard-gateway"'

type Panel = dict[str, Any]


class Layout:
    """Places panels left to right on a 24-column grid, wrapping rows."""

    def __init__(self) -> None:
        self.x = self.y = self.row_height = 0
        self.next_id = 1
        self.panels: list[Panel] = []

    def add(self, panel: Panel, w: int, h: int) -> None:
        if self.x + w > 24:
            self.x, self.y, self.row_height = 0, self.y + self.row_height, 0
        panel["id"] = self.next_id
        panel["gridPos"] = {"x": self.x, "y": self.y, "w": w, "h": h}
        self.next_id += 1
        self.x += w
        self.row_height = max(self.row_height, h)
        self.panels.append(panel)

    def row(self, title: str) -> None:
        if self.x:
            self.x, self.y = 0, self.y + self.row_height
        self.panels.append(
            {
                "id": self.next_id,
                "type": "row",
                "title": title,
                "collapsed": False,
                "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1},
                "panels": [],
            }
        )
        self.next_id += 1
        self.y += 1
        self.row_height = 0


def target(expr: str, legend: str = "", ref: str = "A", **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"refId": ref, "datasource": PROM, "expr": expr}
    if legend:
        out["legendFormat"] = legend
    out.update(extra)
    return out


def timeseries(
    title: str,
    targets: list[dict[str, Any]],
    *,
    unit: str = "short",
    description: str = "",
    stack: bool = False,
    exemplars: bool = False,
) -> Panel:
    for t in targets:
        if exemplars:
            t["exemplar"] = True
    custom: dict[str, Any] = {"fillOpacity": 10, "showPoints": "never", "lineWidth": 1}
    if stack:
        custom["stacking"] = {"mode": "normal", "group": "A"}
    return {
        "type": "timeseries",
        "title": title,
        "description": description,
        "datasource": PROM,
        "targets": targets,
        "fieldConfig": {"defaults": {"unit": unit, "custom": custom}, "overrides": []},
        "options": {
            "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
    }


def stat(
    title: str,
    expr: str,
    *,
    unit: str = "short",
    description: str = "",
    thresholds: list[tuple[float | None, str]] | None = None,
    decimals: int | None = None,
) -> Panel:
    steps = [{"value": v, "color": c} for v, c in (thresholds or [(None, "green")])]
    defaults: dict[str, Any] = {
        "unit": unit,
        "thresholds": {"mode": "absolute", "steps": steps},
    }
    if decimals is not None:
        defaults["decimals"] = decimals
    return {
        "type": "stat",
        "title": title,
        "description": description,
        "datasource": PROM,
        "targets": [target(expr, instant=True)],
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "colorMode": "value",
            "graphMode": "none",
            "textMode": "auto",
        },
    }


def quantiles(
    metric: str,
    by: str = "",
    selector: str = "",
    qs: tuple[float, ...] = (0.5, 0.95, 0.99),
    *,
    prefix: str = "",
    refs: str = "ABCDEFGH",
) -> list[dict[str, Any]]:
    """``histogram_quantile`` targets, one per quantile, optionally split by a label."""
    group = f"le, {by}" if by else "le"
    return [
        target(
            f"histogram_quantile({q}, sum by ({group}) "
            f"(rate({metric}_bucket{{{selector}}}[$__rate_interval])))",
            f"{prefix}p{round(q * 100)}" + (f" {{{{{by}}}}}" if by else ""),
            refs[i],
        )
        for i, q in enumerate(qs)
    ]


def dashboard(
    uid: str, title: str, description: str, layout: Layout, *, variables: list[Panel] | None = None
) -> dict[str, Any]:
    return {
        "uid": uid,
        "title": title,
        "description": description,
        "tags": ["switchboard"],
        "timezone": "browser",
        "schemaVersion": 39,
        "version": 1,
        "editable": False,
        "graphTooltip": 1,
        "refresh": "10s",
        "time": {"from": "now-1h", "to": "now"},
        "templating": {"list": variables or []},
        "annotations": {"list": []},
        "links": [
            {
                "type": "dashboards",
                "tags": ["switchboard"],
                "asDropdown": True,
                "title": "Switchboard",
                "includeVars": False,
                "keepTime": True,
            }
        ],
        "panels": layout.panels,
    }


def query_variable(name: str, label: str, query: str) -> dict[str, Any]:
    return {
        "name": name,
        "label": label,
        "type": "query",
        "datasource": PROM,
        "query": {"query": query, "refId": "PrometheusVariableQueryEditor-VariableQuery"},
        "definition": query,
        "refresh": 2,
        "multi": True,
        "includeAll": True,
        "allValue": ".*",
        "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
        "sort": 1,
    }


# --- 1. overview ------------------------------------------------------------------------


def overview() -> dict[str, Any]:
    sel = 'alias=~"$alias"'
    d = Layout()
    d.add(
        stat(
            "Requests / s",
            f"sum(rate(switchboard_requests_total{{{sel}}}[$__rate_interval]))",
            unit="reqps",
            decimals=2,
        ),
        4,
        4,
    )
    d.add(
        stat(
            "Error rate (5xx)",
            f'sum(rate(switchboard_requests_total{{{sel},status=~"5.."}}[$__rate_interval])) '
            f"/ clamp_min(sum(rate(switchboard_requests_total{{{sel}}}[$__rate_interval])), 1e-9)",
            unit="percentunit",
            thresholds=[(None, "green"), (0.01, "orange"), (0.05, "red")],
            description="Share of requests answered with a 5xx: the gateway could not serve them.",
        ),
        4,
        4,
    )
    d.add(
        stat(
            "Latency p95",
            f"histogram_quantile(0.95, sum by (le) (rate(switchboard_request_duration_seconds_bucket{{{sel}}}[$__rate_interval])))",
            unit="s",
        ),
        4,
        4,
    )
    d.add(
        stat(
            "TTFT p95 (streams)",
            f"histogram_quantile(0.95, sum by (le) (rate(switchboard_ttft_seconds_bucket{{{sel}}}[$__rate_interval])))",
            unit="s",
        ),
        4,
        4,
    )
    d.add(
        stat(
            "Cache hit rate",
            f'sum(rate(switchboard_requests_total{{{sel},cache=~"hit|semantic_hit"}}[$__rate_interval])) '
            f'/ clamp_min(sum(rate(switchboard_requests_total{{{sel},cache!="disabled"}}[$__rate_interval])), 1e-9)',
            unit="percentunit",
            description="Hits over requests on routes with a cache.",
        ),
        4,
        4,
    )
    d.add(
        stat(
            "In flight",
            f"sum(switchboard_inflight_requests{{{JOB}}})",
            description="Chat requests holding an upstream stream right now.",
        ),
        4,
        4,
    )
    d.add(
        timeseries(
            "Requests / s by alias",
            [
                target(
                    f"sum by (alias) (rate(switchboard_requests_total{{{sel}}}[$__rate_interval]))",
                    "{{alias}}",
                )
            ],
            unit="reqps",
            stack=True,
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Requests / s by outcome",
            [
                target(
                    f"sum by (outcome) (rate(switchboard_requests_total{{{sel}}}[$__rate_interval]))",
                    "{{outcome}}",
                )
            ],
            unit="reqps",
            stack=True,
            description="success, upstream_error, client_error, client_disconnect, cancelled.",
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Latency (request received → response complete)",
            quantiles("switchboard_request_duration_seconds", selector=sel),
            unit="s",
            exemplars=True,
            description="Upstream-served requests; whole stream for streams. Diamonds are exemplars: click one to open its trace.",
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Time to first token by model (streams)",
            quantiles("switchboard_ttft_seconds", "model", sel, (0.5, 0.95)),
            unit="s",
            exemplars=True,
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "HTTP status / s",
            [
                target(
                    f"sum by (status) (rate(switchboard_requests_total{{{sel}}}[$__rate_interval]))",
                    "{{status}}",
                )
            ],
            unit="reqps",
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Cache status / s",
            [
                target(
                    f"sum by (cache) (rate(switchboard_requests_total{{{sel}}}[$__rate_interval]))",
                    "{{cache}}",
                )
            ],
            unit="reqps",
            stack=True,
        ),
        12,
        8,
    )
    variables = [
        query_variable("alias", "Alias", "label_values(switchboard_requests_total, alias)")
    ]
    return dashboard(
        "switchboard-overview",
        "Switchboard: overview",
        "Traffic, errors, latency and time to first token across the gateway.",
        d,
        variables=variables,
    )


# --- 2. cost and budgets ----------------------------------------------------------------


def cost() -> dict[str, Any]:
    team = 'team=~"$team"'
    d = Layout()
    d.add(
        stat(
            "Spend in range",
            f"sum(increase(switchboard_cost_usd_total{{{team}}}[$__range]))",
            unit="currencyUSD",
            decimals=4,
        ),
        6,
        4,
    )
    d.add(
        stat(
            "Saved by the cache in range",
            f"sum(increase(switchboard_cache_saved_usd_total{{{team}}}[$__range]))",
            unit="currencyUSD",
            decimals=4,
        ),
        6,
        4,
    )
    d.add(
        stat(
            "Budget blocks in range",
            "sum(increase(switchboard_budget_blocks_total[$__range]))",
            thresholds=[(None, "green"), (1, "orange")],
        ),
        6,
        4,
    )
    d.add(
        stat(
            "Soft budget alerts in range",
            "sum(increase(switchboard_budget_alerts_total[$__range]))",
            thresholds=[(None, "green"), (1, "orange")],
        ),
        6,
        4,
    )
    d.add(
        timeseries(
            "Spend / hour by team",
            [
                target(
                    f"sum by (team) (rate(switchboard_cost_usd_total{{{team}}}[$__rate_interval])) * 3600",
                    "{{team}}",
                )
            ],
            unit="currencyUSD",
            stack=True,
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Spend / hour by model",
            [
                target(
                    f"sum by (model) (rate(switchboard_cost_usd_total{{{team}}}[$__rate_interval])) * 3600",
                    "{{model}}",
                )
            ],
            unit="currencyUSD",
            stack=True,
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Tokens / s by type",
            [
                target(
                    "sum by (type) (rate(switchboard_tokens_total[$__rate_interval]))", "{{type}}"
                )
            ],
            description="As reported by providers. reasoning is part of output.",
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Cache savings / hour by team",
            [
                target(
                    f"sum by (team) (rate(switchboard_cache_saved_usd_total{{{team}}}[$__rate_interval])) * 3600",
                    "{{team}}",
                )
            ],
            unit="currencyUSD",
            stack=True,
        ),
        12,
        8,
    )
    d.add(
        {
            "type": "bargauge",
            "title": "Budget utilization this month (team)",
            "description": "Spend over the hard monthly budget, as of each team's last settled request.",
            "datasource": PROM,
            "targets": [
                target(
                    f"max by (team) (switchboard_budget_utilization_ratio{{{team}}})",
                    "{{team}}",
                    instant=True,
                )
            ],
            "fieldConfig": {
                "defaults": {
                    "unit": "percentunit",
                    "min": 0,
                    "max": 1,
                    "thresholds": {
                        "mode": "absolute",
                        "steps": [
                            {"value": None, "color": "green"},
                            {"value": 0.8, "color": "orange"},
                            {"value": 1, "color": "red"},
                        ],
                    },
                },
                "overrides": [],
            },
            "options": {
                "orientation": "horizontal",
                "displayMode": "gradient",
                "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            },
        },
        12,
        8,
    )
    d.add(
        timeseries(
            "Rate-limit rejections / s",
            [
                target(
                    "sum by (scope, limit) (rate(switchboard_ratelimit_rejections_total[$__rate_interval]))",
                    "{{scope}} {{limit}}",
                )
            ],
            unit="reqps",
        ),
        12,
        8,
    )
    d.row("Ledger (Postgres)")
    d.add(
        {
            "type": "table",
            "title": "Spend this month by team (ledger)",
            "datasource": PG,
            "targets": [
                {
                    "refId": "A",
                    "datasource": PG,
                    "format": "table",
                    "rawQuery": True,
                    "editorMode": "code",
                    "rawSql": (
                        "SELECT t.name AS team, count(*) AS requests, sum(u.cost_usd) AS cost_usd, "
                        "sum(u.saved_usd) AS saved_usd, "
                        "round(100.0 * avg((u.cache_status IN ('exact_hit', 'semantic_hit'))::int), 1) AS cache_hit_pct "
                        "FROM usage_events u JOIN teams t ON t.id = u.team_id "
                        "WHERE u.created_at >= date_trunc('month', now()) "
                        "GROUP BY t.name ORDER BY cost_usd DESC"
                    ),
                }
            ],
            "fieldConfig": {"defaults": {}, "overrides": []},
            "options": {"showHeader": True},
        },
        10,
        9,
    )
    d.add(
        {
            "type": "table",
            "title": "Recent requests (click a trace id to open the trace)",
            "datasource": PG,
            "targets": [
                {
                    "refId": "A",
                    "datasource": PG,
                    "format": "table",
                    "rawQuery": True,
                    "editorMode": "code",
                    "rawSql": (
                        "SELECT u.created_at AS time, t.name AS team, u.requested_model, u.model, u.status, "
                        "u.http_status, u.cache_status, u.fallback_used, u.cost_usd, u.latency_ms, "
                        "u.ttft_ms, u.trace_id FROM usage_events u JOIN teams t ON t.id = u.team_id "
                        "WHERE $__timeFilter(u.created_at) ORDER BY u.created_at DESC LIMIT 100"
                    ),
                }
            ],
            "fieldConfig": {
                "defaults": {},
                "overrides": [
                    {
                        "matcher": {"id": "byName", "options": "trace_id"},
                        "properties": [
                            {
                                "id": "links",
                                "value": [
                                    {
                                        "title": "Open trace",
                                        "url": "",
                                        "internal": {
                                            "datasourceUid": "tempo",
                                            "datasourceName": "Tempo",
                                            "query": {
                                                "query": "${__value.raw}",
                                                "queryType": "traceql",
                                            },
                                        },
                                    }
                                ],
                            }
                        ],
                    }
                ],
            },
            "options": {"showHeader": True, "sortBy": [{"displayName": "time", "desc": True}]},
        },
        14,
        9,
    )
    variables = [query_variable("team", "Team", "label_values(switchboard_cost_usd_total, team)")]
    return dashboard(
        "switchboard-cost",
        "Switchboard: cost and budgets",
        "Spend, tokens, cache savings and budgets, from metrics and the usage ledger.",
        d,
        variables=variables,
    )


# --- 3. reliability ---------------------------------------------------------------------


def reliability() -> dict[str, Any]:
    d = Layout()
    d.add(
        stat(
            "Fallbacks in range",
            "sum(increase(switchboard_fallbacks_total[$__range]))",
            thresholds=[(None, "green"), (1, "orange")],
        ),
        6,
        4,
    )
    d.add(stat("Retries in range", "sum(increase(switchboard_retries_total[$__range]))"), 6, 4)
    d.add(
        stat(
            "Breakers open now",
            "count(max by (model) (switchboard_breaker_state) == 2) or vector(0)",
            thresholds=[(None, "green"), (1, "red")],
        ),
        6,
        4,
    )
    d.add(
        stat(
            "Hedges won in range",
            'sum(increase(switchboard_hedges_total{outcome="won"}[$__range])) or vector(0)',
        ),
        6,
        4,
    )
    d.add(
        {
            "type": "state-timeline",
            "title": "Circuit breakers",
            "description": "Worst state any replica reported per provider/model: closed, half-open, open.",
            "datasource": PROM,
            "targets": [target("max by (model) (switchboard_breaker_state)", "{{model}}")],
            "fieldConfig": {
                "defaults": {
                    "mappings": [
                        {
                            "type": "value",
                            "options": {
                                "0": {"text": "closed", "color": "green"},
                                "1": {"text": "half-open", "color": "orange"},
                                "2": {"text": "open", "color": "red"},
                            },
                        }
                    ],
                    "thresholds": {
                        "mode": "absolute",
                        "steps": [{"value": None, "color": "green"}],
                    },
                },
                "overrides": [],
            },
            "options": {"showValue": "never", "mergeValues": True, "rowHeight": 0.8},
        },
        24,
        7,
    )
    d.add(
        timeseries(
            "Upstream attempts / s by outcome",
            [
                target(
                    "sum by (outcome) (rate(switchboard_attempts_total[$__rate_interval]))",
                    "{{outcome}}",
                )
            ],
            unit="reqps",
            stack=True,
            description="success, an error kind (overloaded, timeout, ...), circuit_open (skipped), refusal, cancelled.",
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Upstream error ratio by model",
            [
                target(
                    'sum by (model) (rate(switchboard_attempts_total{outcome!~"success|cancelled|circuit_open"}[$__rate_interval])) '
                    '/ clamp_min(sum by (model) (rate(switchboard_attempts_total{outcome!="circuit_open"}[$__rate_interval])), 1e-9)',
                    "{{model}}",
                )
            ],
            unit="percentunit",
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Fallbacks / s",
            [
                target(
                    "sum by (from_model, to_model, reason) (rate(switchboard_fallbacks_total[$__rate_interval]))",
                    "{{from_model}} → {{to_model}} ({{reason}})",
                )
            ],
            unit="reqps",
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Retries / s by reason",
            [
                target(
                    "sum by (model, reason) (rate(switchboard_retries_total[$__rate_interval]))",
                    "{{model}} {{reason}}",
                ),
                target(
                    "sum by (provider) (rate(switchboard_retry_budget_exhausted_total[$__rate_interval]))",
                    "budget exhausted {{provider}}",
                    "B",
                ),
            ],
            unit="reqps",
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Breaker transitions",
            [
                target(
                    "sum by (model, state) (increase(switchboard_breaker_transitions_total[$__rate_interval]))",
                    "{{model}} → {{state}}",
                )
            ],
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Hedges / s",
            [
                target(
                    "sum by (alias, outcome) (rate(switchboard_hedges_total[$__rate_interval]))",
                    "{{alias}} {{outcome}}",
                )
            ],
            unit="reqps",
        ),
        12,
        8,
    )
    return dashboard(
        "switchboard-reliability",
        "Switchboard: reliability",
        "Upstream attempts, retries, fallbacks, circuit breakers and hedging.",
        d,
    )


# --- 4. gateway internals ---------------------------------------------------------------


def internals() -> dict[str, Any]:
    d = Layout()
    d.add(stat("Replicas up", f"sum(up{{{JOB}}})", thresholds=[(None, "red"), (1, "green")]), 4, 4)
    d.add(
        stat(
            "Config version",
            f"max by (version) (switchboard_config_info{{{JOB}}})",
            unit="none",
            description="The hash of the active routing config; several values mean replicas disagree.",
        ),
        4,
        4,
    )
    d.add(
        stat(
            "Overhead p99 (pre-upstream)",
            'histogram_quantile(0.99, sum by (le) (rate(switchboard_gateway_overhead_seconds_bucket{phase="pre_upstream"}[$__rate_interval])))',
            unit="s",
            thresholds=[(None, "green"), (0.025, "orange"), (0.05, "red")],
            description="Request received to upstream request sent. The target is 25 ms at p99 (PLAN.md §0.1).",
        ),
        4,
        4,
    )
    d.add(
        stat(
            "Usage queue depth",
            "sum(switchboard_usage_queue_depth)",
            thresholds=[(None, "green"), (1000, "orange"), (8000, "red")],
        ),
        4,
        4,
    )
    d.add(
        stat(
            "Usage events dropped in range",
            "sum(increase(switchboard_usage_events_dropped_total[$__range]))",
            thresholds=[(None, "green"), (1, "red")],
        ),
        4,
        4,
    )
    d.add(
        stat(
            "Degraded requests in range",
            "sum(increase(switchboard_degraded_total[$__range]))",
            thresholds=[(None, "green"), (1, "orange")],
        ),
        4,
        4,
    )
    d.add(
        timeseries(
            "Gateway overhead",
            [
                *quantiles(
                    "switchboard_gateway_overhead_seconds",
                    selector='phase="pre_upstream"',
                    qs=(0.5, 0.99),
                    prefix="pre-upstream ",
                ),
                *quantiles(
                    "switchboard_gateway_overhead_seconds",
                    selector='phase="first_chunk_forward"',
                    qs=(0.5, 0.99),
                    prefix="first chunk ",
                    refs="CD",
                ),
            ],
            unit="s",
            exemplars=True,
            description="pre_upstream: request received to upstream request sent. first chunk: first content bytes read to first chunk written.",
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "In-flight streams by replica",
            [target(f"switchboard_inflight_requests{{{JOB}}}", "{{instance}}")],
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Usage ledger writer",
            [
                target(
                    "sum(rate(switchboard_usage_events_written_total[$__rate_interval]))",
                    "written / s",
                ),
                target(
                    "sum(rate(switchboard_usage_events_dropped_total[$__rate_interval]))",
                    "dropped / s",
                    "B",
                ),
                target(
                    "sum(rate(switchboard_usage_write_errors_total[$__rate_interval]))",
                    "failed batches / s",
                    "C",
                ),
                target("sum(switchboard_usage_queue_depth)", "queue depth", "D"),
            ],
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Degraded subsystems / s",
            [
                target(
                    "sum by (subsystem) (rate(switchboard_degraded_total[$__rate_interval]))",
                    "{{subsystem}}",
                )
            ],
            unit="reqps",
            description="Requests served with Redis or Postgres unavailable: limits, settlement, auth, cache.",
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Cache lookups / s",
            [
                target(
                    "sum by (tier, result) (rate(switchboard_cache_lookups_total[$__rate_interval]))",
                    "{{tier}} {{result}}",
                )
            ],
            unit="reqps",
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Cache hit latency by tier",
            quantiles("switchboard_cache_hit_duration_seconds", "tier", qs=(0.5, 0.99)),
            unit="s",
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Config reloads",
            [
                target(
                    "sum by (trigger, result) (increase(switchboard_config_reloads_total[$__rate_interval]))",
                    "{{trigger}} {{result}}",
                )
            ],
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Auth failures / s",
            [
                target(
                    "sum by (reason) (rate(switchboard_auth_failures_total[$__rate_interval]))",
                    "{{reason}}",
                )
            ],
            unit="reqps",
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Guardrail actions / s",
            [
                target(
                    "sum by (guardrail, stage, action) (rate(switchboard_guardrail_actions_total[$__rate_interval]))",
                    "{{guardrail}} {{stage}} {{action}}",
                )
            ],
            unit="reqps",
            description="rewritten: a request changed; redacted: one per match; blocked: refused or cut off.",
        ),
        12,
        8,
    )
    d.add(
        timeseries(
            "Prompt registry lookups / s",
            [
                target(
                    "sum by (result) (rate(switchboard_prompt_resolutions_total[$__rate_interval]))",
                    "{{result}}",
                )
            ],
            unit="reqps",
        ),
        12,
        8,
    )
    d.row("Process")
    d.add(
        timeseries(
            "Resident memory",
            [target(f"process_resident_memory_bytes{{{JOB}}}", "{{instance}}")],
            unit="bytes",
        ),
        8,
        8,
    )
    d.add(
        timeseries(
            "CPU (cores)",
            [target(f"rate(process_cpu_seconds_total{{{JOB}}}[$__rate_interval])", "{{instance}}")],
        ),
        8,
        8,
    )
    d.add(
        timeseries("Open file descriptors", [target(f"process_open_fds{{{JOB}}}", "{{instance}}")]),
        8,
        8,
    )
    return dashboard(
        "switchboard-internals",
        "Switchboard: gateway internals",
        "The gateway's own overhead, in-flight streams, the usage queue, config reloads and process health.",
        d,
    )


DASHBOARDS = {
    "overview.json": overview,
    "cost.json": cost,
    "reliability.json": reliability,
    "internals.json": internals,
}


def render() -> dict[str, bytes]:
    return {
        name: orjson.dumps(build(), option=orjson.OPT_INDENT_2 | orjson.OPT_SORT_KEYS) + b"\n"
        for name, build in DASHBOARDS.items()
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if the files are stale")
    args = parser.parse_args(argv)
    rendered = render()
    stale = [
        n
        for n, data in rendered.items()
        if not (OUT / n).exists() or (OUT / n).read_bytes() != data
    ]
    extra = sorted(p.name for p in OUT.glob("*.json") if p.name not in rendered)
    if args.check:
        for name in stale:
            print(f"stale: {OUT / name} (run `make dashboards`)", file=sys.stderr)
        for name in extra:
            print(f"not generated: {OUT / name}", file=sys.stderr)
        return 1 if stale or extra else 0
    OUT.mkdir(parents=True, exist_ok=True)
    for name, data in rendered.items():
        (OUT / name).write_bytes(data)
    for name in extra:
        (OUT / name).unlink()
        print(f"removed {name}")
    print(f"wrote {len(rendered)} dashboards to {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
