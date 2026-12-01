"""The report generator's arithmetic, on synthetic run files."""

import gzip
import json
from pathlib import Path

import pytest
from bench import report


def test_quantile_interpolates_inside_buckets_like_prometheus() -> None:
    # 100 observations: 50 in (0, 1], 40 in (1, 2], 10 in (2, 4].
    buckets = [(1.0, 50.0), (2.0, 90.0), (4.0, 100.0), (float("inf"), 100.0)]
    assert report._quantile(0.5, buckets) == pytest.approx(1.0)
    assert report._quantile(0.75, buckets) == pytest.approx(1.625)
    assert report._quantile(0.99, buckets) == pytest.approx(3.8)
    assert report._quantile(0.5, [(1.0, 0.0), (float("inf"), 0.0)]) is None


def test_quantile_in_the_overflow_bucket_returns_the_last_bound() -> None:
    assert report._quantile(0.99, [(1.0, 10.0), (float("inf"), 100.0)]) == 1.0


METRICS = """\
# HELP switchboard_gateway_overhead_seconds x
switchboard_gateway_overhead_seconds_bucket{{le="0.001",phase="pre_upstream"}} {a}
switchboard_gateway_overhead_seconds_bucket{{le="0.002",phase="pre_upstream"}} {b}
switchboard_gateway_overhead_seconds_bucket{{le="+Inf",phase="pre_upstream"}} {b}
switchboard_gateway_overhead_seconds_count{{phase="pre_upstream"}} {b}
"""


def _write_run(root: Path, name: str, target: str, ttft_p99: float) -> dict[str, object]:
    path = root / "runs" / name
    path.mkdir(parents=True)
    summary = {
        "metrics": {
            "ttft_ms": {"values": {"med": 300.0, "p(95)": 310.0, "p(99)": ttft_p99, "max": 400.0}},
            "stream_ms": {"values": {"med": 2300.0, "p(99)": 2400.0}},
            "completed": {"values": {"count": 600}},
            "failed": {"values": {"passes": 1, "fails": 599}},
        }
    }
    (path / "k6-summary.json").write_text(json.dumps(summary))
    (path / "gateway-metrics-measure-start.txt").write_text(METRICS.format(a=10, b=10))
    (path / "gateway-metrics-end.txt").write_text(METRICS.format(a=60, b=110))
    stats = [
        {
            "t": 15.0,
            "Name": "switchboard-bench-gateway-1",
            "CPUPerc": "40.0%",
            "MemUsage": "100MiB / 15GiB",
        },
        {
            "t": 16.0,
            "Name": "switchboard-bench-gateway-1",
            "CPUPerc": "60.0%",
            "MemUsage": "120MiB / 15GiB",
        },
        {"t": 16.5, "Name": "switchboard-bench-gateway-1", "CPUPerc": "--", "MemUsage": "0B / 0B"},
        {
            "t": 99.0,
            "Name": "switchboard-bench-gateway-1",
            "CPUPerc": "99.0%",
            "MemUsage": "999MiB / 15GiB",
        },
    ]
    lines = "\n".join(json.dumps(s) for s in stats)
    (path / "docker-stats.jsonl.gz").write_bytes(gzip.compress(lines.encode()))
    return {
        "name": name,
        "target": target,
        "vus": 200,
        "rep": 1,
        "loadavg_before": [1.0, 1.0, 1.0],
        "loadavg_after": [2.0, 2.0, 2.0],
        "measure_started_at": 10.0,
        "measure_ended_at": 70.0,
    }


def test_render_computes_added_latency_overhead_and_resources(tmp_path: Path) -> None:
    runs = [
        _write_run(tmp_path, "direct-200-r1", "direct", 320.0),
        _write_run(tmp_path, "gateway-200-r1", "gateway", 333.0),
    ]
    manifest = {
        "command": "uv run python -m bench.run --levels 200",
        "started_at": "2026-11-27T00:00:00+00:00",
        "parameters": {
            "levels": [200],
            "reps": 1,
            "warmup_s": 30,
            "duration_s": 60,
            "prompt_tokens": 500,
        },
        "environment": {
            "host": {
                "cpu_model": "CPU",
                "logical_cpus": 8,
                "memory_gib": 16,
                "kernel": "6.6",
                "wsl": True,
                "loadavg": [1, 1, 1],
            },
            "docker": {
                "server_version": "29",
                "operating_system": "Docker Desktop",
                "other_running_containers": ["x"],
            },
            "git": {"sha": "abcdef1234567890", "dirty": False},
            "cpusets": {"gateway": "0,1"},
            "fake_profile": "# comment\nttft_ms: 300\nchunks: 100\n",
        },
        "runs": runs,
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    text = report.render(tmp_path)

    # p99 TTFT: gateway 333 - direct 320 = +13 ms; within the 25 ms gate.
    assert "| 200 | +0 ms | +0 ms | +13 ms |" in text
    assert "This run measured +13 ms, within the target." in text
    # 100 observations in the window: 50 in (0, 1ms], 50 in (1, 2ms] -> p50 = 1.00 ms.
    assert "| 200 | 1.00 ms | 1.98 ms |" in text
    # CPU from the two in-window numeric samples only (40%, 60%); mem peak 120 MiB.
    assert "50% / 60% | 120 MiB" in text
    assert "1/600" in text
    assert "ttft_ms: 300, chunks: 100" in text


def _capacity_run(
    root: Path, path: str, target: str, rate: int, *, p99: float, failed: int, dropped: int = 0
) -> dict[str, object]:
    name = f"{path}-{target}-{rate}rps-r1"
    run_path = root / "runs" / name
    run_path.mkdir(parents=True)
    metrics: dict[str, object] = {
        "ttft_ms": {"values": {"med": 300.0, "p(99)": p99}},
        "stream_ms": {"values": {"med": 2300.0, "p(99)": 2400.0}},
        "completed": {"values": {"count": rate * 60 - failed}},
        "failed": {"values": {"passes": failed, "fails": rate * 60 - failed}},
    }
    if dropped:
        metrics["dropped_iterations"] = {"values": {"count": dropped}}
    (run_path / "k6-summary.json").write_text(json.dumps({"metrics": metrics}))
    return {
        "name": name,
        "path": path,
        "target": target,
        "vus": None,
        "rate": rate,
        "rep": 1,
        "loadavg_before": [1.0, 1.0, 1.0],
        "loadavg_after": [1.0, 1.0, 1.0],
        "measure_started_at": 0.0,
        "measure_ended_at": 60.0,
    }


def test_capacity_verdict_applies_every_threshold(tmp_path: Path) -> None:
    direct = _capacity_run(tmp_path, "openai", "direct", 40, p99=320, failed=0)
    fine = _capacity_run(tmp_path, "openai", "gateway", 40, p99=340, failed=0)
    assert report.capacity_verdict(tmp_path, fine, direct).passed

    slow = _capacity_run(tmp_path, "anthropic", "gateway", 40, p99=346, failed=0)
    verdict = report.capacity_verdict(tmp_path, slow, direct)
    assert not verdict.passed
    assert verdict.added_p99_ms == 26
    assert "p99 TTFT +26 ms over direct" in verdict.summary

    erring = _capacity_run(tmp_path, "openai", "gateway", 41, p99=330, failed=3)
    assert "3/2460 failed" in report.capacity_verdict(tmp_path, erring, direct).summary
    dropping = _capacity_run(tmp_path, "openai", "gateway", 42, p99=330, failed=0, dropped=5)
    assert "5 requests dropped" in report.capacity_verdict(tmp_path, dropping, direct).summary
    assert not report.capacity_verdict(tmp_path, None, direct).passed


def test_capacity_report_names_the_highest_passing_rate_per_path(tmp_path: Path) -> None:
    runs = [
        _capacity_run(tmp_path, "openai", "direct", 20, p99=320, failed=0),
        _capacity_run(tmp_path, "openai", "gateway", 20, p99=330, failed=0),
        _capacity_run(tmp_path, "openai", "direct", 40, p99=320, failed=0),
        _capacity_run(tmp_path, "openai", "gateway", 40, p99=400, failed=0),
        _capacity_run(tmp_path, "anthropic", "direct", 20, p99=320, failed=0),
        _capacity_run(tmp_path, "anthropic", "gateway", 20, p99=390, failed=0),
    ]
    manifest = {
        "kind": "capacity",
        "command": "uv run python -m bench.run --mode capacity",
        "started_at": "2026-11-30T00:00:00+00:00",
        "parameters": {
            "mode": "capacity",
            "reps": 1,
            "warmup_s": 10,
            "duration_s": 60,
            "prompt_tokens": 500,
        },
        "environment": {
            "host": {
                "cpu_model": "CPU",
                "logical_cpus": 8,
                "memory_gib": 16,
                "kernel": "6.6",
                "wsl": False,
                "loadavg": [0.1, 0.1, 0.1],
            },
            "docker": {
                "server_version": "29",
                "operating_system": "Linux",
                "other_running_containers": [],
            },
            "git": {"sha": "abcdef1234567890", "dirty": False},
            "cpusets": {"gateway": "0,1"},
            "fake_profile": "ttft_ms: 300\n",
            "files_sha256": {"deploy/compose.bench.yaml": "x"},
        },
        "runs": runs,
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    text = report.render(tmp_path)
    assert "| openai | 20 | 20.0 | 20.0 | +0 ms | +10 ms | 0/1200 | 0 | pass |" in text
    assert "**fail:** p99 TTFT +80 ms over direct" in text
    assert "(pass-through):** highest passing rate **20 new streams/s**" in text
    assert "(translation):** highest passing rate below the lowest rate tried" in text
    assert "10% of requests sampled" in text
