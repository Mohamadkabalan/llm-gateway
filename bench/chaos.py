"""Chaos test: fallback under failure (PLAN.md §16.2).

    uv run python -m bench.chaos                       # both scenarios, fallback on and off
    uv run python -m bench.chaos --scenarios kill --duration 120 --fault-at 40 --heal-at 80

k6 holds a constant number of streams open against the alias ``smart`` (the fake in
Anthropic format, with a second fake in OpenAI format as its fallback) or against
``smart-nofallback`` (the same primary alone), while this script breaks the primary:

* ``kill``: ``docker kill`` the primary's container at ``--fault-at``, start it again at
  ``--heal-at``.
* ``degrade``: through the fake's control API, make the primary 30 s slow to its first
  token (past the 3 s first-token timeout in config/routing.chaos.yaml) and answer 30%
  of requests with 529 overloaded, then heal it.

Each run starts from a fresh stack, so no breaker state carries over. Every request's
start time, outcome and TTFT is kept (``requests.csv.gz``), with the gateway's breaker
state and fallback counters sampled every second (``metrics.jsonl.gz``) and the fault
times (``events.json``). ``bench/chaos_report.py`` turns those files into the tables
and charts; nothing is typed by hand.
"""

import argparse
import contextlib
import csv
import datetime as dt
import gzip
import io
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from bench import chaos_report
from bench.run import BENCH_KEY, COMPOSE, REPO, capture_environment, down_stack, results_dir

SCENARIOS = ("kill", "degrade")
ALIASES = {"on": "smart", "off": "smart-nofallback"}
STACK_ENV = {"SB_BENCH_ROUTING": "routing.chaos.yaml"}
DEGRADE = {"ttft_ms": 30000, "fault": "status", "status": 529, "fault_rate": 0.3}

# Runs inside the gateway container: one JSON line per second with the metrics the
# report needs. One long-lived exec instead of one per sample keeps the probe cheap.
_SAMPLER = r"""
import json, re, sys, time, urllib.request
pattern = re.compile(
    r'^(switchboard_breaker_state|switchboard_fallbacks_total|switchboard_attempts_total'
    r'|switchboard_requests_total)(\{[^}]*\})? (\S+)$')
while True:
    now = time.time()
    try:
        text = urllib.request.urlopen('http://127.0.0.1:9100/metrics', timeout=2).read().decode()
        rows = [m.groups() for m in map(pattern.match, text.splitlines()) if m]
        print(json.dumps({'t': now, 'm': [[n, l or '', float(v)] for n, l, v in rows]}), flush=True)
    except Exception as exc:
        print(json.dumps({'t': now, 'error': str(exc)}), flush=True)
    time.sleep(max(0.0, 1.0 - (time.time() - now)))
"""


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    run_dir = results_dir("chaos", scratch=args.scratch)
    run_dir.mkdir(parents=True)
    manifest: dict[str, Any] = {
        "kind": "chaos",
        "started_at": _now(),
        "command": " ".join(["uv run python -m bench.chaos", *(argv or sys.argv[1:])]),
        "parameters": {
            "scenarios": args.scenarios,
            "fallback": args.fallback,
            "vus": args.vus,
            "duration_s": args.duration,
            "fault_at_s": args.fault_at,
            "heal_at_s": args.heal_at,
            "fail_sleep_s": args.fail_sleep,
            "degrade": DEGRADE,
            "routing": "config/routing.chaos.yaml",
            "fake_profile": "config/fake/chaos.yaml",
        },
        "environment": capture_environment(),
        "runs": [],
    }
    _write_json(run_dir / "manifest.json", manifest)
    print(f"Results: {run_dir.relative_to(REPO)}")
    try:
        _sh([*COMPOSE, "build", "gateway", "k6"], env=dict(os.environ), quiet=True)
        for scenario in args.scenarios:
            for fallback in args.fallback:
                manifest["runs"].append(run_one(run_dir, scenario, fallback, args))
                _write_json(run_dir / "manifest.json", manifest)
    finally:
        manifest["finished_at"] = _now()
        _write_json(run_dir / "manifest.json", manifest)
        down_stack()
    markdown = chaos_report.render(run_dir)
    (run_dir / "report.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


def run_one(
    run_dir: Path, scenario: str, fallback: str, args: argparse.Namespace
) -> dict[str, Any]:
    name = f"{scenario}-fallback-{fallback}"
    out = run_dir / "runs" / name
    out.mkdir(parents=True)
    print(f"[{_now()}] {name}: {args.vus} streams for {args.duration}s")

    down_stack()  # fresh Redis: no breaker state from the previous run
    env = {**os.environ, **STACK_ENV}
    _sh(
        [*COMPOSE, "up", "-d", "--wait", "gateway", "fake-primary", "fake-secondary"],
        env=env,
        quiet=True,
    )

    _warm_up(out, ALIASES[fallback], args, env)
    k6_env = {
        "TARGET_URL": "http://gateway:8080/v1/chat/completions",
        "MODEL": ALIASES[fallback],
        "API_KEY": BENCH_KEY,
        "VUS": str(args.vus),
        "WARMUP_S": "0",
        "DURATION_S": str(args.duration),
        "PROMPT_TOKENS": "200",
        "RECORD": "1",
        "FAIL_SLEEP_S": str(args.fail_sleep),
        "SUMMARY_PATH": "/results/k6-summary.json",
    }
    command = [*COMPOSE, "run", "--rm", "-T", "--name", f"switchboard-bench-k6-chaos-{name}"]
    command += ["--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{out}:/results"]
    for key, value in k6_env.items():
        command += ["-e", f"{key}={value}"]
    command += ["k6", "run", "--quiet", "--no-color", "--out", "csv=/results/samples.csv.gz"]
    command += ["/scripts/chat_stream.js"]

    events: list[dict[str, Any]] = []
    with _sample_metrics(out / "metrics.jsonl", env):
        with (out / "k6.log").open("w") as log:
            k6 = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, env=env)
        started = time.time()
        events.append({"event": "load_started", "t": started})
        _at(started + args.fault_at)
        events.append({"event": "fault", "t": time.time(), "action": _fault(scenario, env)})
        _at(started + args.heal_at)
        events.append({"event": "heal", "t": time.time(), "action": _heal(scenario, env)})
        exit_code = k6.wait()
        events.append({"event": "load_finished", "t": time.time()})
    _write_json(out / "events.json", events)
    _gzip(out / "metrics.jsonl")
    kept = _compact_samples(out / "samples.csv.gz", out / "requests.csv.gz")
    (out / "samples.csv.gz").unlink(missing_ok=True)
    print(f"  k6 exit {exit_code}; {kept} requests recorded")
    return {
        "name": name,
        "scenario": scenario,
        "fallback": fallback,
        "alias": ALIASES[fallback],
        "k6_exit_code": exit_code,
        "requests": kept,
        "command": " ".join(command).replace(BENCH_KEY, "<bench-key>"),
    }


def _warm_up(out: Path, alias: str, args: argparse.Namespace, env: dict[str, str]) -> None:
    """10 s of light load first, so the measured run does not start on a cold gateway
    (empty key cache and connection pools) with every stream opening at once."""
    command = [*COMPOSE, "run", "--rm", "-T", "--user", f"{os.getuid()}:{os.getgid()}"]
    command += ["-v", f"{out}:/results"]
    for key, value in {
        "TARGET_URL": "http://gateway:8080/v1/chat/completions",
        "MODEL": alias,
        "API_KEY": BENCH_KEY,
        "VUS": str(max(1, args.vus // 4)),
        "WARMUP_S": "10",
        "DURATION_S": "0",
        "PROMPT_TOKENS": "200",
        "SUMMARY_PATH": "/results/warmup-summary.json",
    }.items():
        command += ["-e", f"{key}={value}"]
    command += ["k6", "run", "--quiet", "--no-color", "/scripts/chat_stream.js"]
    _sh(command, env=env, quiet=True)
    (out / "warmup-summary.json").unlink(missing_ok=True)


def _fault(scenario: str, env: dict[str, str]) -> str:
    if scenario == "kill":
        _sh([*COMPOSE, "kill", "fake-primary"], env=env, quiet=True)
        return "docker compose kill fake-primary"
    _control("PUT", DEGRADE, env)
    return f"PUT /_control/behavior {json.dumps(DEGRADE)}"


def _heal(scenario: str, env: dict[str, str]) -> str:
    if scenario == "kill":
        _sh([*COMPOSE, "start", "fake-primary"], env=env, quiet=True)
        return "docker compose start fake-primary"
    _control("DELETE", None, env)
    return "DELETE /_control/behavior"


def _control(method: str, body: dict[str, Any] | None, env: dict[str, str]) -> None:
    data = "None" if body is None else repr(json.dumps(body).encode())
    script = (
        "import urllib.request; "
        f"req = urllib.request.Request('http://127.0.0.1:8000/_control/behavior', data={data}, "
        f"method='{method}', headers={{'content-type': 'application/json'}}); "
        "urllib.request.urlopen(req, timeout=5).read()"
    )
    _sh([*COMPOSE, "exec", "-T", "fake-primary", "python", "-c", script], env=env, quiet=True)


@contextlib.contextmanager
def _sample_metrics(path: Path, env: dict[str, str]) -> Iterator[None]:
    command = [*COMPOSE, "exec", "-T", "gateway", "python", "-u", "-c", _SAMPLER]
    with path.open("w", encoding="utf-8") as sink:
        proc = subprocess.Popen(command, stdout=sink, stderr=subprocess.DEVNULL, env=env)
        try:
            yield
        finally:
            proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=10)


def _compact_samples(raw: Path, compact: Path) -> int:
    """Keep only the per-request ``req_ms`` samples, as ``t0_ms,end_ms,ok,code,ms``."""
    if not raw.exists():
        return 0
    rows: list[tuple[int, int, int, int, int]] = []
    with gzip.open(raw, "rt", encoding="utf-8", newline="") as handle:
        for record in csv.DictReader(handle):
            if record.get("metric_name") != "req_ms":
                continue
            tags = dict(
                part.split("=", 1) for part in (record.get("extra_tags") or "").split("&") if part
            )
            # k6's CSV timestamps are whole seconds; the t1 tag has the end in ms.
            end_ms = int(tags.get("t1", 0))
            rows.append(
                (
                    int(tags.get("t0", 0)),
                    end_ms,
                    int(tags.get("ok", 0)),
                    int(tags.get("code", 0)),
                    round(float(record["metric_value"])),
                )
            )
    rows.sort()
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(("t0_ms", "end_ms", "ok", "code", "ms"))
    writer.writerows(rows)
    # mtime=0 keeps the file byte-identical for identical data.
    compact.write_bytes(gzip.compress(buffer.getvalue().encode(), mtime=0))
    return len(rows)


def _gzip(path: Path) -> None:
    path.with_name(path.name + ".gz").write_bytes(gzip.compress(path.read_bytes(), mtime=0))
    path.unlink()


def _at(when: float) -> None:
    delay = when - time.time()
    if delay > 0:
        threading.Event().wait(delay)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="bench.chaos",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--scenarios", type=lambda s: s.split(","), default=list(SCENARIOS))
    parser.add_argument("--fallback", type=lambda s: s.split(","), default=["on", "off"])
    parser.add_argument("--vus", type=int, default=100, help="concurrent streams")
    parser.add_argument("--duration", type=int, default=360, help="seconds of load")
    parser.add_argument("--fault-at", type=int, default=120, help="seconds into the load")
    parser.add_argument("--heal-at", type=int, default=240, help="seconds into the load")
    parser.add_argument(
        "--fail-sleep", type=float, default=1.0, help="client back-off after a failed request (s)"
    )
    parser.add_argument("--scratch", action="store_true", help="write to bench/results/scratch-*")
    args = parser.parse_args(argv)
    if unknown := set(args.scenarios) - set(SCENARIOS):
        parser.error(f"unknown scenarios: {', '.join(sorted(unknown))}")
    if unknown := set(args.fallback) - set(ALIASES):
        parser.error("--fallback takes on, off or both")
    if not 0 < args.fault_at < args.heal_at < args.duration:
        parser.error("need 0 < --fault-at < --heal-at < --duration")
    return args


def _sh(command: list[str], *, env: dict[str, str], quiet: bool = False) -> None:
    subprocess.run(
        command, check=True, cwd=REPO, env=env, stdout=subprocess.DEVNULL if quiet else None
    )


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


if __name__ == "__main__":
    sys.exit(main())
