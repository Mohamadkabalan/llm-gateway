"""Replay the cost demo through the gateway and read the results from its ledger.

    uv run python -m bench.costdemo.run                  # simulated tokens, real prices
    uv run python -m bench.costdemo.run --live --approve-usd 5    # real providers

Each configuration (PLAN.md §16.3) replays the main workload with its own team and
virtual key; the key's tag (``config-a`` … ``config-d``) selects the configuration's
routing rule in ``config/routing.costdemo.yaml``. The sensitivity table replays the
other workloads under configuration B. Every number in the report comes from the
gateway's own ledger (``usage_events``), exported to ``ledger.csv.gz``.

``--live`` uses real providers (keys from ``.env``) and real money:

1. A pilot replays the first ``--pilot`` requests under configuration A and reads
   their cost from the ledger.
2. The full run's cost is projected from it as if every configuration cost as much as A
   (an upper bound: caching and routing only lower it).
3. Nothing more is sent unless ``--approve-usd`` covers the projection. Each team also
   gets a hard budget, so the gateway itself stops the run if the projection was wrong.
"""

import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from bench.costdemo import report
from bench.run import COMPOSE, REPO, capture_environment, down_stack, results_dir

CONFIGS = ("a", "b", "c", "d")
SENSITIVITY = ("zipf-0", "zipf-0.6", "zipf-1.0", "zipf-1.2")
HERE = Path(__file__).resolve().parent
LEDGER_SQL = """
COPY (
  SELECT t.name AS team, u.route_rule, u.model, u.status, u.cache_status,
         u.input_tokens, u.output_tokens, u.cost_usd, u.saved_usd, u.cost_estimated,
         u.latency_ms
  FROM usage_events u JOIN teams t ON t.id = u.team_id
  WHERE t.name LIKE 'cd-%'
  ORDER BY t.name, u.created_at, u.id
) TO STDOUT WITH CSV HEADER
"""


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    kind = "costdemo-live" if args.live else "costdemo"
    run_dir = results_dir(kind, scratch=args.scratch)
    run_dir.mkdir(parents=True)
    (run_dir / "replays").mkdir()
    workloads = json.loads((HERE / "workloads.json").read_text(encoding="utf-8"))
    plan = [(config, "main") for config in args.configs]
    if not args.live and not args.no_sensitivity:
        plan += [("b", name) for name in SENSITIVITY]
    manifest: dict[str, Any] = {
        "kind": kind,
        "started_at": _now(),
        "command": " ".join(["uv run python -m bench.costdemo.run", *(argv or sys.argv[1:])]),
        "parameters": {
            "live": args.live,
            "routing": f"config/{_routing(args)}",
            "fake_profile": None if args.live else "config/fake/costdemo.yaml",
            "plan": plan,
        },
        "workloads": {
            "meta": workloads["meta"],
            "sha256": _sha256(HERE / "workloads.json"),
            "prompts_sha256": _sha256(HERE / "prompts.jsonl.gz"),
            "rates": {
                name: {k: v for k, v in w.items() if k != "requests"}
                for name, w in workloads["workloads"].items()
            },
        },
        "environment": capture_environment(),
        "replays": [],
    }
    _write_json(run_dir / "manifest.json", manifest)
    print(f"Results: {run_dir.relative_to(REPO)}")

    env = {
        **os.environ,
        "SB_BENCH_ROUTING": _routing(args),
        "SB_BENCH_FAKE_PROFILE": "costdemo.yaml",
    }
    if args.live:
        env |= _provider_keys()
    try:
        down_stack()
        _sh([*COMPOSE, "build", "gateway"], env=env)
        _sh([*COMPOSE, "up", "-d", "--wait", "gateway", "fake-provider"], env=env)
        if args.live and not _pilot(run_dir, args, env, manifest):
            return 1
        budget = args.approve_usd / len(plan) if args.live else None
        for config, workload in plan:
            entry = _replay(run_dir, config, workload, args, env, budget=budget)
            manifest["replays"].append(entry)
            _write_json(run_dir / "manifest.json", manifest)
        _export_ledger(run_dir, env, expected=sum(e["requests"] for e in manifest["replays"]))
    finally:
        manifest["finished_at"] = _now()
        _write_json(run_dir / "manifest.json", manifest)
        down_stack()
    markdown = report.render(run_dir)
    (run_dir / "report.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


def _pilot(
    run_dir: Path, args: argparse.Namespace, env: dict[str, str], manifest: dict[str, Any]
) -> bool:
    entry = _replay(run_dir, "a", "main", args, env, budget=1.0, limit=args.pilot, team="cd-pilot")
    rows = _export_ledger(run_dir, env, expected=entry["requests"], name="pilot-ledger.csv.gz")
    spent = sum(float(row["cost_usd"]) for row in rows)
    projection = spent / max(entry["requests"], 1) * 1000 * len(args.configs)
    manifest["pilot"] = {**entry, "cost_usd": spent, "projected_usd": projection}
    _write_json(run_dir / "manifest.json", manifest)
    print(
        f"Pilot: {entry['requests']} requests cost ${spent:.4f}. Projected upper bound for "
        f"{len(args.configs)} configuration(s) x 1,000 requests: ${projection:.2f}."
    )
    if args.approve_usd is None or args.approve_usd < projection:
        print(
            f"Stopping: rerun with --approve-usd {projection:.2f} (or more) to spend it.",
            file=sys.stderr,
        )
        return False
    return True


def _replay(
    run_dir: Path,
    config: str,
    workload: str,
    args: argparse.Namespace,
    env: dict[str, str],
    *,
    budget: float | None,
    limit: int | None = None,
    team: str | None = None,
) -> dict[str, Any]:
    team = team or f"cd-{config}-{workload}"
    print(f"[{_now()}] {team}: configuration {config.upper()}, workload {workload}")
    team_command = ["switchboard", "create-team", team]
    if budget is not None:
        team_command += ["--budget", f"{budget:.2f}"]
    _exec(team_command, env)
    created = _exec(
        [
            "switchboard",
            "create-key",
            "--team",
            team,
            "--name",
            "replay",
            "--tags",
            f"config-{config}",
        ],
        env,
    )
    secret = created.strip().splitlines()[-1]
    command = [*COMPOSE, "run", "--rm", "--no-deps", "-T", "-e", "COSTDEMO_KEY"]
    command += ["-v", f"{HERE}:/costdemo:ro", "--entrypoint", "python", "setup"]
    command += ["/costdemo/replay.py", "--base-url", "http://gateway:8080", "--workload", workload]
    if not args.live:
        command.append("--simulate")
    if limit is not None:
        command += ["--limit", str(limit)]
    started = time.time()
    out = run_dir / "replays" / f"{team}.jsonl"
    with out.open("w", encoding="utf-8") as sink:
        subprocess.run(
            command, check=True, cwd=REPO, stdout=sink, env={**env, "COSTDEMO_KEY": secret}
        )
    lines = out.read_text(encoding="utf-8").splitlines()
    failed = sum(json.loads(line)["status"] != 200 for line in lines)
    out.with_name(out.name + ".gz").write_bytes(gzip.compress(out.read_bytes(), mtime=0))
    out.unlink()
    print(f"  {len(lines)} requests in {time.time() - started:.0f}s, {failed} not 200")
    return {
        "team": team,
        "config": config,
        "workload": workload,
        "requests": len(lines),
        "not_ok": failed,
        "wall_s": round(time.time() - started, 1),
        "command": " ".join(command),
    }


def _export_ledger(
    run_dir: Path, env: dict[str, str], *, expected: int, name: str = "ledger.csv.gz"
) -> list[dict[str, str]]:
    """Wait for the usage queue to flush every row, then export the ledger."""
    deadline = time.time() + 60
    while True:
        text = _psql(LEDGER_SQL, env)
        rows = report.parse_csv(text)
        if len(rows) >= expected or time.time() > deadline:
            break
        time.sleep(1)
    (run_dir / name).write_bytes(gzip.compress(text.encode(), mtime=0))
    if len(rows) < expected:
        print(f"warning: the ledger has {len(rows)} rows, expected {expected}", file=sys.stderr)
    return rows


def _psql(sql: str, env: dict[str, str]) -> str:
    command = [*COMPOSE, "exec", "-T", "postgres", "psql", "-U", "bench", "-d", "bench"]
    command += ["-v", "ON_ERROR_STOP=1", "-q", "-c", " ".join(sql.split())]
    return subprocess.run(
        command, check=True, cwd=REPO, env=env, capture_output=True, text=True
    ).stdout


def _exec(command: list[str], env: dict[str, str]) -> str:
    return subprocess.run(
        [*COMPOSE, "exec", "-T", "gateway", *command],
        check=True,
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
    ).stdout


def _provider_keys() -> dict[str, str]:
    """ANTHROPIC_API_KEY and OPENAI_API_KEY from .env, never echoed or written down."""
    keys: dict[str, str] = {}
    path = REPO / ".env"
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        name, _, value = line.partition("=")
        if name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY") and value.strip():
            keys[name] = value.strip()
    if "ANTHROPIC_API_KEY" not in keys:
        raise SystemExit("--live needs ANTHROPIC_API_KEY in .env")
    return keys


def _routing(args: argparse.Namespace) -> str:
    return "routing.costdemo.live.yaml" if args.live else "routing.costdemo.yaml"


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="bench.costdemo.run",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--configs", type=lambda s: s.split(","), default=list(CONFIGS))
    parser.add_argument("--no-sensitivity", action="store_true")
    parser.add_argument("--live", action="store_true", help="real providers (costs money)")
    parser.add_argument("--pilot", type=int, default=50, help="live: pilot requests")
    parser.add_argument("--approve-usd", type=float, help="live: the most you agree to spend")
    parser.add_argument("--scratch", action="store_true")
    args = parser.parse_args(argv)
    if unknown := set(args.configs) - set(CONFIGS):
        parser.error(f"unknown configurations: {', '.join(sorted(unknown))}")
    return args


def _sh(command: list[str], *, env: dict[str, str]) -> None:
    subprocess.run(command, check=True, cwd=REPO, env=env, stdout=subprocess.DEVNULL)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


if __name__ == "__main__":
    sys.exit(main())
