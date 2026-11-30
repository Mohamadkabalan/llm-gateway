"""The Grafana dashboards and alert rules (PLAN.md §10), validated in CI without Grafana.

* The committed JSON is what ``scripts/grafana_dashboards.py`` generates.
* Every panel has a unique id, sits on the 24-column grid and uses a provisioned
  datasource; every template variable a query uses is defined.
* Every ``switchboard_*`` metric a query or alert names is one the gateway exports,
  so renaming a metric cannot silently empty a panel.

``tests/integration/test_observability_stack.py`` runs every query against the stack.
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from prometheus_client import REGISTRY
from scripts import grafana_dashboards

import switchboard.app
import switchboard.providers.thinking  # noqa: F401
from tests.support import REPO_ROOT

GRAFANA = REPO_ROOT / "deploy" / "grafana"
DASHBOARDS = sorted((GRAFANA / "dashboards").glob("*.json"))
_METRIC = re.compile(r"\b(switchboard_[a-z0-9_]+)")
_VARIABLE = re.compile(r"\$(\w+)")
_BUILTIN_VARIABLES = {"__rate_interval", "__range", "__interval", "__timeFilter", "__value"}
_SUFFIXES = ("_total", "_bucket", "_count", "_sum", "_created")


def exported_metrics() -> set[str]:
    names: set[str] = set()
    for family in REGISTRY.collect():
        names.add(family.name)
        names.update(sample.name for sample in family.samples)
        names.update(family.name + suffix for suffix in _SUFFIXES)
    return names


def panels(board: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for panel in board["panels"]:
        yield panel
        yield from panel.get("panels", [])


def provisioned_datasources() -> set[str]:
    config = yaml.safe_load((GRAFANA / "provisioning/datasources/datasources.yaml").read_text())
    return {d["uid"] for d in config["datasources"]}


def test_committed_dashboards_are_generated() -> None:
    assert grafana_dashboards.main(["--check"]) == 0, "run `make dashboards`"
    assert [p.name for p in DASHBOARDS] == sorted(grafana_dashboards.DASHBOARDS)


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.stem)
def test_dashboard_structure(path: Path) -> None:
    board = json.loads(path.read_text())
    assert board["uid"].startswith("switchboard-")
    assert "switchboard" in board["tags"]
    ids = [p["id"] for p in panels(board)]
    assert len(ids) == len(set(ids)), "panel ids must be unique"
    datasources = provisioned_datasources()
    variables = {v["name"] for v in board["templating"]["list"]} | _BUILTIN_VARIABLES
    for panel in panels(board):
        grid = panel["gridPos"]
        assert grid["x"] >= 0, panel["title"]
        assert grid["x"] + grid["w"] <= 24, panel["title"]
        if panel["type"] == "row":
            continue
        assert panel["datasource"]["uid"] in datasources, panel["title"]
        assert panel["targets"], panel["title"]
        refs = [t["refId"] for t in panel["targets"]]
        assert len(refs) == len(set(refs)), panel["title"]
        for t in panel["targets"]:
            assert t["datasource"]["uid"] in datasources
            query = t.get("expr") or t.get("rawSql") or ""
            assert query, panel["title"]
            used = set(_VARIABLE.findall(query))
            assert used <= variables, f"{panel['title']}: undefined {used - variables}"


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.stem)
def test_dashboard_queries_name_exported_metrics(path: Path) -> None:
    exported = exported_metrics()
    board = json.loads(path.read_text())
    queries = [t.get("expr", "") for p in panels(board) for t in p.get("targets", [])]
    queries += [v.get("definition", "") for v in board["templating"]["list"]]
    named = {m for q in queries for m in _METRIC.findall(q)}
    assert named, "a dashboard with no switchboard metrics"
    assert named <= exported, f"unknown metrics: {sorted(named - exported)}"


def test_alert_rules() -> None:
    config = yaml.safe_load((GRAFANA / "provisioning/alerting/rules.yaml").read_text())
    rules = [rule for group in config["groups"] for rule in group["rules"]]
    assert len({r["uid"] for r in rules}) == len(rules)
    exported = exported_metrics()
    datasources = provisioned_datasources() | {"__expr__"}
    for rule in rules:
        refs = {d["refId"] for d in rule["data"]}
        assert rule["condition"] in refs, rule["uid"]
        assert rule["noDataState"] in {"OK", "NoData", "Alerting"}
        assert rule["labels"]["severity"] in {"warning", "critical"}
        assert rule["annotations"]["summary"]
        for query in rule["data"]:
            assert query["datasourceUid"] in datasources
            expr = query["model"].get("expr", "")
            assert set(_METRIC.findall(expr)) <= exported, rule["uid"]
    titles = {r["title"] for r in rules}
    assert {"Soft budget reached", "Circuit breaker open", "Usage events dropped"} <= titles
