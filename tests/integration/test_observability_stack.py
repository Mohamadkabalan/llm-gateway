"""Phase 6 observability acceptance against the compose stack (`make up`, then
`make test-integration`).

* One SDK request shows up in Prometheus, with its cost and latency, within a scrape
  interval or two.
* Its trace is in Tempo, with the attempt, retry and fallback spans; the ledger row
  and the latency histogram's exemplar carry the same trace id.
* Grafana has provisioned the four dashboards, the three datasources and the alert
  rules, and every dashboard query runs without an error.
"""

import asyncio
import json
import os
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import httpx
import openai
import pytest

from tests.integration.test_accounting_stack import NewKey, gateway, new_key, pg, rows
from tests.support import REPO_ROOT

pytestmark = pytest.mark.integration
__all__ = ["gateway", "new_key", "pg"]  # fixtures, imported for pytest

DASHBOARDS = sorted((REPO_ROOT / "deploy/grafana/dashboards").glob("*.json"))


def url(name: str, default: str) -> str:
    return os.environ.get(name, default)


@pytest.fixture
async def prometheus() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        base_url=url("SB_PROMETHEUS_URL", "http://127.0.0.1:7090"), timeout=10
    ) as client:
        yield client


@pytest.fixture
async def grafana() -> AsyncIterator[httpx.AsyncClient]:
    user = os.environ.get("GRAFANA_ADMIN_USER")
    password = os.environ.get("GRAFANA_ADMIN_PASSWORD")
    if not (user and password):
        pytest.skip("GRAFANA_ADMIN_USER/PASSWORD are not set (run via `make test-integration`)")
    async with httpx.AsyncClient(
        base_url=url("SB_GRAFANA_URL", "http://127.0.0.1:7300"), auth=(user, password), timeout=20
    ) as client:
        yield client


async def until[T](probe: Any, within: float = 20.0) -> T:
    """Poll ``probe`` (async, returns a value or None) until it returns something."""
    deadline = time.monotonic() + within
    while True:
        value = await probe()
        if value is not None:
            return value  # type: ignore[no-any-return]
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.5)


async def instant(prometheus: httpx.AsyncClient, query: str) -> list[dict[str, Any]]:
    body = (await prometheus.get("/api/v1/query", params={"query": query})).json()
    assert body["status"] == "success", body
    return list(body["data"]["result"])


async def test_one_request_shows_cost_latency_and_its_trace(
    gateway: str,
    new_key: NewKey,
    pg: asyncpg.Connection[asyncpg.Record],
    prometheus: httpx.AsyncClient,
) -> None:
    secret, key_id = await new_key()
    team = await pg.fetchval(
        "SELECT t.name FROM teams t JOIN api_keys k ON k.team_id = t.id WHERE k.id = $1", key_id
    )
    client = openai.AsyncOpenAI(base_url=f"{gateway}/v1", api_key=secret, max_retries=0)
    try:
        # fake-retry: fake Claude fails with 503, is retried once, then fake-chat serves.
        completion = await client.chat.completions.create(
            model="fake-retry",
            messages=[{"role": "user", "content": f"observe {uuid.uuid4()}"}],
            extra_body={
                # only the Anthropic-format primary sees this fault
                "provider_options": {"anthropic": {"fake": {"fault": "status", "status": 503}}}
            },
        )
    finally:
        await client.close()
    assert completion.choices[0].message.content

    # cost and latency in Prometheus within a scrape or two (scrape interval: 5 s)
    async def cost() -> float | None:
        result = await instant(prometheus, f'sum(switchboard_cost_usd_total{{team="{team}"}})')
        return float(result[0]["value"][1]) if result else None

    assert await until(cost, within=15) > 0
    latency = await instant(
        prometheus, 'sum(switchboard_request_duration_seconds_count{alias="fake-retry"})'
    )
    assert float(latency[0]["value"][1]) >= 1

    # the ledger row carries the trace id
    (row,) = await rows(pg, key_id, at_least=1)
    trace_id = row["trace_id"]
    assert trace_id is not None
    assert len(trace_id) == 32

    # the trace in Tempo: retry and fallback, one span per attempt
    async with httpx.AsyncClient(
        base_url=url("SB_TEMPO_URL", "http://127.0.0.1:7320"), timeout=10
    ) as tempo:

        async def fetch() -> list[dict[str, Any]] | None:
            response = await tempo.get(f"/api/v2/traces/{trace_id}")
            if response.status_code != 200:
                return None
            spans = [
                span
                for batch in response.json().get("trace", {}).get("resourceSpans", [])
                for scope in batch["scopeSpans"]
                for span in scope["spans"]
            ]
            return spans if any(s["name"] == "settle" for s in spans) else None

        spans: list[dict[str, Any]] = await until(fetch, within=30)
    names = sorted(s["name"] for s in spans)
    assert names.count("chat fake-claude") == 2
    assert names.count("chat fake-chat") == 1
    assert {"POST /v1/chat/completions", "auth", "route", "admission", "stream", "settle"} <= set(
        names
    )

    def attrs(span: dict[str, Any]) -> dict[str, Any]:
        return {a["key"]: next(iter(a["value"].values())) for a in span.get("attributes", [])}

    claude = sorted(
        (s for s in spans if s["name"] == "chat fake-claude"),
        key=lambda s: int(s["startTimeUnixNano"]),
    )
    assert attrs(claude[1]).get("switchboard.retry") is True
    assert all(attrs(s).get("error.type") == "overloaded" for s in claude)
    root = next(s for s in spans if s["name"] == "POST /v1/chat/completions")
    assert attrs(root)["switchboard.model"] == "fake/fake-chat"

    # an exemplar on the latency histogram links back to this trace
    async def exemplar() -> bool | None:
        response = await prometheus.get(
            "/api/v1/query_exemplars",
            params={
                "query": 'switchboard_request_duration_seconds_bucket{alias="fake-retry"}',
                "start": time.time() - 600,
                "end": time.time(),
            },
        )
        found = {
            e["labels"].get("trace_id")
            for series in response.json()["data"]
            for e in series["exemplars"]
        }
        return True if trace_id in found else None

    assert await until(exemplar, within=15)


async def test_grafana_provisions_dashboards_datasources_and_alerts(
    grafana: httpx.AsyncClient,
) -> None:
    found = (await grafana.get("/api/search", params={"tag": "switchboard"})).json()
    expected = {json.loads(p.read_text())["uid"] for p in DASHBOARDS}
    # a subset: a Grafana volume from before Phase 6 may still hold the old process
    # dashboard (Grafana keeps a provisioned dashboard whose file went away while it was
    # stopped; delete it in the UI or with `make clean`)
    assert expected <= {d["uid"] for d in found}
    for uid in ("prometheus", "tempo", "postgres"):
        health = (await grafana.get(f"/api/datasources/uid/{uid}/health")).json()
        assert health["status"] == "OK", (uid, health)
    rules = (await grafana.get("/api/v1/provisioning/alert-rules")).json()
    assert len(rules) >= 10
    assert all(r["folderUID"] for r in rules)


async def test_every_dashboard_query_runs(grafana: httpx.AsyncClient) -> None:
    """Each panel query through Grafana's own query API, as the dashboard runs it."""
    now = int(time.time() * 1000)
    failures: list[str] = []
    for path in DASHBOARDS:
        board = json.loads(path.read_text())
        for panel in [p for p in board["panels"] if p["type"] != "row"]:
            for target in panel["targets"]:
                query = dict(target)
                for name in ("expr", "rawSql"):
                    if name in query:
                        query[name] = query[name].replace("$alias", ".*").replace("$team", ".*")
                query.update(intervalMs=15000, maxDataPoints=100)
                response = await grafana.post(
                    "/api/ds/query",
                    json={"queries": [query], "from": str(now - 3_600_000), "to": str(now)},
                )
                result = response.json().get("results", {}).get(query["refId"], {})
                if response.status_code != 200 or result.get("error"):
                    failures.append(
                        f"{path.stem} / {panel['title']}: {result.get('error') or response.text}"
                    )
    assert not failures, "\n".join(failures)
