"""Tables and charts for a chaos run (``bench/chaos.py``), from its files only.

    uv run python -m bench.chaos_report bench/results/chaos-<id> [--charts docs/img]

* Time zero is when the load started; the fault and heal times come from
  ``events.json``.
* In the charts, a request belongs to the 5 s window in which it **started**.
* In the phase table, *before* is the requests that **ended** before the fault, *during*
  every other request that started before the heal (so a stream cut off by the fault
  counts as during), and *after* the requests that started after the heal.
* "Success" is a stream that completed with content and no error event.
* Breaker state and fallback counts come from the gateway's metrics, sampled each
  second inside the gateway container.
"""

import argparse
import csv
import gzip
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from bench import svgchart

WINDOW_S = 5.0
PRIMARY_MODEL = "fake-anthropic/fake-claude"
SCENARIO_TITLES = {
    "kill": ("Primary killed", "docker kill, then docker start"),
    "degrade": ("Primary degraded", "30 s to first token and 30% 529s, then healed"),
}
BAND_LABELS = {"kill": "primary down", "degrade": "primary degraded"}
STATE_CLASSES = {1.0: "half", 2.0: "open"}


def render(run_dir: Path) -> str:
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    runs = [analyze(run_dir / "runs" / entry["name"], entry) for entry in manifest["runs"]]
    params = manifest["parameters"]
    env = manifest["environment"]
    host = env["host"]
    lines = [
        f"# Chaos: {run_dir.name}",
        "",
        f"- **Command:** `{manifest['command']}`",
        f"- **Code:** git `{env['git']['sha'][:12]}`"
        f"{' (uncommitted changes)' if env['git']['dirty'] else ''}; started "
        f"{manifest['started_at']}",
        f"- **Machine:** {host['cpu_model']}, {host['logical_cpus']} logical CPUs; load average "
        f"at start {', '.join(f'{x:.2f}' for x in host['loadavg'])}; "
        f"{len(env['docker']['other_running_containers'])} unrelated containers running",
        f"- **Load:** {params['vus']} concurrent streams for {params['duration_s']} s; the fault "
        f"at {params['fault_at_s']} s, healed at {params['heal_at_s']} s; a client that gets an "
        f"error waits {params['fail_sleep_s']:g} s before its next request",
        f"- **Routing:** `{params['routing']}` (alias `smart` with fallback, "
        "`smart-nofallback` without); upstream profile "
        f"`{params['fake_profile']}`",
        "",
        "## Results",
        "",
        "Success rate and p95 time to first token by phase. *Before*: requests that ended "
        "before the fault. *During*: every other request that started before the heal, "
        "including streams the fault cut off. *After*: requests that started after the heal.",
        "",
        "| Scenario | Fallback | Requests | Success before | during | after "
        "| p95 TTFT before | during | after | Fallbacks | Breaker opened | Breaker closed |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for run in runs:
        phases = run["phases"]
        lines.append(
            "| "
            + " | ".join(
                [
                    run["scenario"],
                    run["fallback"],
                    str(run["requests"]),
                    *(_pct(phases[p]["success"]) for p in ("before", "during", "after")),
                    *(_ms(phases[p]["ttft_p95"]) for p in ("before", "during", "after")),
                    f"{run['fallbacks']:.0f}",
                    _after(run["breaker_opened"], "after the fault"),
                    _after(run["breaker_closed"], "after the heal"),
                ]
            )
            + " |"
        )
    lines += [
        "",
        "Breaker times are the first sample showing the primary's breaker open after the "
        "fault, and the first showing it closed again after the heal (1 s sampling). Each "
        "failed half-open probe doubles the breaker's cooldown, up to `max_cooldown` (30 s, "
        "60 s, 120 s with this config), so a primary that stays down through several probes "
        "is retried only when the latest cooldown ends: without a fallback, clients keep "
        "getting errors until then, even though the provider has recovered.",
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


def analyze(path: Path, entry: dict[str, Any]) -> dict[str, Any]:
    events = {e["event"]: e for e in json.loads((path / "events.json").read_text(encoding="utf-8"))}
    zero = events["load_started"]["t"]
    fault = events["fault"]["t"] - zero
    heal = events["heal"]["t"] - zero
    end = events["load_finished"]["t"] - zero
    requests = _requests(path / "requests.csv.gz", zero)
    windows = _windows(requests, end)
    phases = {
        "before": _phase([r for r in requests if r["end"] < fault]),
        "during": _phase([r for r in requests if r["end"] >= fault and r["t"] < heal]),
        "after": _phase([r for r in requests if r["t"] >= heal]),
    }
    samples = _samples(path / "metrics.jsonl.gz", zero)
    states = [(s["t"], s["breaker"].get(PRIMARY_MODEL, 0.0)) for s in samples]
    opened = next((t - fault for t, state in states if t >= fault and state == 2.0), None)
    closed = next((t - heal for t, state in states if t >= heal and state == 0.0), None)
    fallbacks = (samples[-1]["fallbacks"] - samples[0]["fallbacks"]) if samples else 0.0
    return {
        **entry,
        "fault": fault,
        "heal": heal,
        "end": end,
        "requests": len(requests),
        "windows": windows,
        "phases": phases,
        "states": states,
        "breaker_opened": opened,
        "breaker_closed": closed,
        "fallbacks": fallbacks,
    }


def _requests(path: Path, zero: float) -> list[dict[str, Any]]:
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        return [
            {
                "t": int(row["t0_ms"]) / 1000 - zero,
                "end": int(row["end_ms"]) / 1000 - zero,
                "ok": row["ok"] == "1",
                "ms": int(row["ms"]),
            }
            for row in csv.DictReader(handle)
        ]


def _windows(requests: list[dict[str, Any]], end: float) -> list[dict[str, Any]]:
    buckets: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for request in requests:
        if request["t"] >= 0:
            buckets[int(request["t"] // WINDOW_S)].append(request)
    return [
        {"t": (index + 0.5) * WINDOW_S, **_phase(buckets.get(index, []))}
        for index in range(int(end // WINDOW_S))
    ]


def _phase(requests: list[dict[str, Any]]) -> dict[str, Any]:
    ttfts = sorted(r["ms"] for r in requests if r["ok"])
    return {
        "n": len(requests),
        "success": sum(r["ok"] for r in requests) / len(requests) if requests else None,
        "ttft_p95": _percentile(ttfts, 0.95),
    }


def _percentile(values: list[int], q: float) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return float(values[0])
    return statistics.quantiles(values, n=100, method="inclusive")[round(q * 100) - 1]


def _samples(path: Path, zero: float) -> list[dict[str, Any]]:
    out = []
    for line in gzip.decompress(path.read_bytes()).decode("utf-8").splitlines():
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "m" not in raw:
            continue
        breaker: dict[str, float] = {}
        fallbacks = 0.0
        for name, labels, value in raw["m"]:
            if name == "switchboard_breaker_state":
                breaker[_label(labels, "model")] = value
            elif name == "switchboard_fallbacks_total":
                fallbacks += value
        out.append({"t": raw["t"] - zero, "breaker": breaker, "fallbacks": fallbacks})
    return out


def _label(labels: str, key: str) -> str:
    marker = f'{key}="'
    start = labels.find(marker)
    if start < 0:
        return ""
    start += len(marker)
    return labels[start : labels.find('"', start)]


def write_charts(run_dir: Path, out_dir: Path) -> list[Path]:
    """One SVG per scenario: success rate and p95 TTFT, fallback on vs off."""
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    runs = [analyze(run_dir / "runs" / entry["name"], entry) for entry in manifest["runs"]]
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for scenario in dict.fromkeys(run["scenario"] for run in runs):
        group = {run["fallback"]: run for run in runs if run["scenario"] == scenario}
        reference = group.get("on") or next(iter(group.values()))
        x_max = reference["end"]
        names = {"on": "fallback on", "off": "fallback off"}
        slots = {"on": 1, "off": 2}
        success = [
            svgchart.Series(
                names[key],
                slots[key],
                [
                    (w["t"], None if w["success"] is None else w["success"] * 100)
                    for w in run["windows"]
                ],
            )
            for key, run in group.items()
        ]
        ttft = [
            svgchart.Series(
                names[key], slots[key], [(w["t"], w["ttft_p95"]) for w in run["windows"]]
            )
            for key, run in group.items()
        ]
        ttft_max = max(
            (point[1] for series in ttft for point in series.points if point[1] is not None),
            default=1000.0,
        )
        title, subtitle = SCENARIO_TITLES[scenario]
        strip = None
        if "on" in group:
            strip = svgchart.Strip("breaker*", _segments(group["on"]["states"], x_max))
        svg = svgchart.render(
            [
                svgchart.Panel(
                    f"{title}: share of requests that succeeded",
                    f"{subtitle}. Per 5 s window by request start. *The primary's breaker "
                    "(fallback-on run).",
                    100.0,
                    lambda v: f"{v:.0f}%",
                    success,
                ),
                svgchart.Panel(
                    "p95 time to first token (successful requests)",
                    "Per 5 s window. Gaps are windows with no successful request.",
                    _round_up(ttft_max),
                    lambda v: f"{v / 1000:.1f} s" if v >= 1000 else f"{v:.0f} ms",
                    ttft,
                ),
            ],
            x_max=x_max,
            x_label="seconds since the load started",
            bands=[svgchart.Band(reference["fault"], reference["heal"], BAND_LABELS[scenario])],
            strip=strip,
            description=f"{title}: success rate and p95 TTFT with and without fallback "
            f"({run_dir.name})",
        )
        target = out_dir / f"chaos-{scenario}.svg"
        target.write_text(svg, encoding="utf-8")
        written.append(target)
    return written


def _segments(states: list[tuple[float, float]], x_max: float) -> list[tuple[float, float, str]]:
    """Consecutive samples in the same non-closed state, merged into one bar each."""
    segments: list[tuple[float, float, str]] = []
    for (t, state), (t_next, _) in zip(states, [*states[1:], (x_max, 0.0)], strict=True):
        if state not in STATE_CLASSES or t >= x_max:
            continue
        css, start, end = STATE_CLASSES[state], max(t, 0.0), min(t_next, x_max)
        if segments and segments[-1][2] == css and abs(segments[-1][1] - start) < 1.5:
            segments[-1] = (segments[-1][0], end, css)
        else:
            segments.append((start, end, css))
    return segments


def _round_up(value: float) -> float:
    for step in (500, 1000, 2000, 5000, 10000):
        if value <= step * 5:
            return step * (int(value // step) + 1)
    return value


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def _ms(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0f} ms"


def _after(value: float | None, what: str) -> str:
    return "never" if value is None else f"{value:.0f} s {what}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bench.chaos_report", description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--charts", type=Path, help="also write the SVG charts to this directory")
    args = parser.parse_args(argv)
    markdown = render(args.run_dir)
    (args.run_dir / "report.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    if args.charts:
        for path in write_charts(args.run_dir, args.charts):
            print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
