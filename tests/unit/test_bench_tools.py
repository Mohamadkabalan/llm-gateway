"""The measurement tooling: workload building, chaos analysis, charts and the docs
generator, on synthetic files (no Docker)."""

import gzip
import json
import random
from pathlib import Path
from typing import Any

import pytest
import yaml
from bench import chaos_report, docs, svgchart
from bench.costdemo import build_workload, variants
from bench.costdemo import report as costdemo_report

REPO = Path(__file__).resolve().parents[2]

# --- cost demo ---------------------------------------------------------------------------


def test_variants_are_lexical_paraphrases_and_zero_is_the_original() -> None:
    prompt = "What is a polygon?"
    assert variants.apply(prompt, 0) == prompt
    rewrites = {variants.apply(prompt, v) for v in range(1, variants.VARIANTS + 1)}
    assert len(rewrites) == variants.VARIANTS
    assert prompt not in rewrites
    assert all("polygon" in text for text in rewrites)
    with pytest.raises(ValueError, match="unknown variant"):
        variants.apply(prompt, variants.VARIANTS + 1)


def test_zipf_draws_repeat_more_as_the_exponent_grows() -> None:
    catalog = list(range(5000))
    rates = [
        build_workload._rates(build_workload._draw(random.Random(42), catalog, s))[
            "exact_duplicate_rate"
        ]
        for s in (0.0, 0.8, 1.2)
    ]
    assert rates == sorted(rates)
    assert rates[0] < 0.15 < rates[2]


def test_rates_count_only_identical_repeats_as_duplicates() -> None:
    sequence = [[1, 0], [1, 0], [1, 3], [1, 3], [2, 0]]
    rates = build_workload._rates(sequence)
    assert rates["exact_duplicate_rate"] == pytest.approx(2 / 5)
    assert rates["paraphrase_rate"] == pytest.approx(1 / 5)  # the first [1, 3] only
    assert rates["distinct_prompts"] == 2


def test_committed_workload_matches_its_recorded_rates() -> None:
    data = json.loads((REPO / "bench/costdemo/workloads.json").read_text(encoding="utf-8"))
    assert data["meta"]["sha256"] == build_workload.SHA256
    with gzip.open(REPO / "bench/costdemo/prompts.jsonl.gz", "rt", encoding="utf-8") as handle:
        ids = {json.loads(line)["id"] for line in handle}
    for workload in data["workloads"].values():
        assert len(workload["requests"]) == build_workload.REQUESTS
        recomputed = build_workload._rates(workload["requests"])
        assert recomputed["exact_duplicate_rate"] == workload["exact_duplicate_rate"]
        assert {prompt_id for prompt_id, _ in workload["requests"]} <= ids


def test_simulated_and_live_cost_demo_configs_share_aliases_and_rules() -> None:
    sim = yaml.safe_load((REPO / "config/routing.costdemo.yaml").read_text(encoding="utf-8"))
    live = yaml.safe_load((REPO / "config/routing.costdemo.live.yaml").read_text(encoding="utf-8"))
    assert sim["aliases"] == live["aliases"]
    assert sim["rules"] == live["rules"]
    assert sim["models"].keys() == live["models"].keys()
    assert all("fake-provider" in p["base_url"] for p in sim["providers"].values())
    assert not any("fake" in p["base_url"] for p in live["providers"].values())


def _ledger_row(team: str, **fields: str) -> dict[str, str]:
    row = {
        "team": team,
        "route_rule": "config-a",
        "model": "anthropic/claude-sonnet-5-5",
        "status": "ok",
        "cache_status": "disabled",
        "input_tokens": "10",
        "output_tokens": "10",
        "cost_usd": "0.010000000",
        "saved_usd": "0",
        "cost_estimated": "f",
        "latency_ms": "100",
    }
    return row | fields


def test_cost_demo_summary_reads_the_ledger_columns() -> None:
    rows = [
        _ledger_row("cd-d-main", cache_status="exact_hit", cost_usd="0", saved_usd="0.01"),
        _ledger_row("cd-d-main", cache_status="semantic_hit", cost_usd="0.0001"),
        _ledger_row("cd-d-main", route_rule="config-d-short", latency_ms="300"),
        _ledger_row("cd-d-main", status="upstream_error", latency_ms="500"),
    ]
    stats = costdemo_report.summarize(rows)
    assert stats["requests"] == 4
    assert str(stats["cost"]) == "0.020100000"
    assert stats["exact_hits"] == stats["semantic_hits"] == stats["short"] == 0.25
    assert stats["p50_ms"] == 200
    assert stats["errors"] == 1


# --- chaos ---------------------------------------------------------------------------------


def _chaos_run(root: Path) -> dict[str, Any]:
    run = root / "runs" / "kill-fallback-on"
    run.mkdir(parents=True)
    zero = 1_000.0
    events = [
        {"event": "load_started", "t": zero},
        {"event": "fault", "t": zero + 20},
        {"event": "heal", "t": zero + 40},
        {"event": "load_finished", "t": zero + 60},
    ]
    (run / "events.json").write_text(json.dumps(events))
    rows = ["t0_ms,end_ms,ok,code,ms"]
    for second in range(60):
        start = int((zero + second) * 1000)
        ok = not 20 <= second < 25  # five seconds of failures after the fault
        rows.append(f"{start},{start + 2000},{int(ok)},200,{300 if ok else 2000}")
    (run / "requests.csv.gz").write_bytes(gzip.compress("\n".join(rows).encode()))
    samples = []
    for second in range(61):
        state = 2.0 if 22 <= second < 45 else 0.0
        metrics = [
            ["switchboard_breaker_state", '{model="fake-anthropic/fake-claude"}', state],
            ["switchboard_fallbacks_total", '{alias="smart"}', float(second)],
        ]
        samples.append(json.dumps({"t": zero + second, "m": metrics}))
    (run / "metrics.jsonl.gz").write_bytes(gzip.compress("\n".join(samples).encode()))
    return {"name": "kill-fallback-on", "scenario": "kill", "fallback": "on"}


def test_chaos_analysis_splits_phases_and_reads_the_breaker(tmp_path: Path) -> None:
    entry = _chaos_run(tmp_path)
    result = chaos_report.analyze(tmp_path / "runs" / entry["name"], entry)
    phases = result["phases"]
    # Requests last 2 s, so "before" is the ones that ended before the fault at 20 s.
    assert phases["before"]["n"] == 18
    assert phases["before"]["success"] == 1.0
    assert phases["during"]["n"] == 22  # started at 18..39 s
    assert phases["during"]["success"] == pytest.approx(17 / 22)
    assert phases["after"]["n"] == 20
    assert result["breaker_opened"] == pytest.approx(2)
    assert result["breaker_closed"] == pytest.approx(5)
    assert result["fallbacks"] == 60
    assert len(result["windows"]) == 12
    assert result["windows"][4]["success"] == 0.0  # 20-25 s


def test_breaker_samples_merge_into_one_bar_per_period() -> None:
    states = [(float(t), 2.0 if 10 <= t < 20 else 0.0) for t in range(30)]
    states += [(30.0, 1.0), (31.0, 0.0)]
    assert chaos_report._segments(states, 40) == [(10.0, 20.0, "open"), (30.0, 31.0, "half")]


def test_charts_are_standalone_svg_with_both_themes(tmp_path: Path) -> None:
    panel = svgchart.Panel(
        "Share",
        "sub",
        100.0,
        lambda v: f"{v:.0f}%",
        [svgchart.Series("on", 1, [(0, 50), (5, None), (10, 100)])],
    )
    svg = svgchart.render(
        [panel],
        x_max=10,
        x_label="s",
        bands=[svgchart.Band(2, 4, "down")],
        strip=svgchart.Strip("breaker", [(2, 4, "open")]),
        description="test <chart>",
    )
    assert svg.startswith("<svg")
    assert svg.rstrip().endswith("</svg>")
    assert "prefers-color-scheme: dark" in svg
    assert "test &lt;chart&gt;" in svg
    assert svg.count("<polyline") == 2  # the None splits the line


# --- the docs generator ------------------------------------------------------------------


def _manifest(load: float, others: list[str], kind: str = "chaos") -> dict[str, Any]:
    return {
        "kind": kind,
        "started_at": "2026-11-30T00:00:00+00:00",
        "command": "x",
        "environment": {
            "host": {"loadavg": [load, 0, 0]},
            "docker": {"other_running_containers": others},
        },
        "runs": [],
    }


def test_runs_on_a_busy_machine_are_flagged_noisy(tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text(json.dumps(_manifest(0.4, [])))
    assert docs.noise(tmp_path) == []
    (tmp_path / "manifest.json").write_text(json.dumps(_manifest(6.0, ["a", "b"])))
    reasons = docs.noise(tmp_path)
    assert "load average 6.0 at start (quiet is ≤ 1)" in reasons
    assert "2 unrelated containers running" in reasons


def test_latest_published_run_per_kind_ignores_scratch(tmp_path: Path) -> None:
    for name, started in (
        ("chaos-a", "2026-11-01T00:00:00"),
        ("chaos-b", "2026-11-02T00:00:00"),
        ("scratch-chaos-c", "2026-11-03T00:00:00"),
    ):
        (tmp_path / name).mkdir()
        manifest = _manifest(0, []) | {"started_at": started}
        (tmp_path / name / "manifest.json").write_text(json.dumps(manifest))
    assert docs.latest_runs(tmp_path) == {"chaos": tmp_path / "chaos-b"}


def test_readme_block_is_replaced_between_markers_only() -> None:
    text = f"intro\n{docs.START}\nold\n{docs.END}\noutro\n"
    assert docs.replace_block(text, "new") == f"intro\n{docs.START}\nnew\n{docs.END}\noutro\n"
    assert docs.replace_block("no markers", "new") == "no markers"


def test_readme_has_the_headline_markers() -> None:
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert readme.count(docs.START) == readme.count(docs.END) == 1
