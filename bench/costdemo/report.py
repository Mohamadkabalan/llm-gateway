"""The cost demo's tables, from a run's ``ledger.csv.gz`` and ``manifest.json`` only.

    uv run python -m bench.costdemo.report bench/results/costdemo-<id>

* **Cost** is ``sum(cost_usd)`` over the configuration's ledger rows: provider-priced
  tokens plus, in configuration D, the embedding calls the semantic cache makes.
* **Hits** are rows with ``cache_status`` ``exact_hit`` or ``semantic_hit``.
* **On Haiku** is the share of requests that the short-prompt rule routed to ``fast``.
* **Without the cache** (sensitivity table) is ``cost + saved``: every hit's ledger row
  records what the original answer cost as ``saved_usd``.
"""

import csv
import gzip
import io
import json
import statistics
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

CONFIG_NAMES = {
    "a": "A: everything on Sonnet 5.5",
    "b": "B: A + exact cache",
    "c": "C: B + short prompts on Haiku 5.5",
    "d": "D: C + semantic cache",
}
SHORT_RULES = {"config-c-short", "config-d-short"}


def parse_csv(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def render(run_dir: Path) -> str:
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    rows = parse_csv(gzip.decompress((run_dir / "ledger.csv.gz").read_bytes()).decode())
    by_team: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        by_team.setdefault(row["team"], []).append(row)
    rates = manifest["workloads"]["rates"]
    live = manifest["parameters"]["live"]
    meta = manifest["workloads"]["meta"]
    env = manifest["environment"]
    main = rates["main"]
    lines = [
        f"# Cost demo: {run_dir.name}",
        "",
        f"- **Command:** `{manifest['command']}`",
        f"- **Code:** git `{env['git']['sha'][:12]}`"
        f"{' (uncommitted changes)' if env['git']['dirty'] else ''}; started "
        f"{manifest['started_at']}",
        "- **Mode:** "
        + (
            "live: real providers, real usage and cost"
            if live
            else "simulated tokens, real prices. The fake provider answers with as many "
            "tokens as the dataset's reference answer (about 4 characters per token) and "
            "counts prompt tokens as request bytes / 4; prices are the real rows in "
            "`config/pricing/2026-11-27.yaml`. Latencies are the fake's, so only their "
            "relative sizes mean anything."
        ),
        f"- **Workload:** 1,000 requests sampled from `{meta['dataset']}` (revision "
        f"`{meta['revision'][:12]}`, {meta['license']}) with `{meta['command']}`. Main "
        f"workload: Zipf s = {main['zipf_s']}, {main['exact_duplicate_rate']:.1%} exact "
        f"duplicates, {main['paraphrase_rate']:.1%} paraphrases (lexical), "
        f"{main['distinct_prompts']} distinct prompts.",
        f"- **Routing:** `{manifest['parameters']['routing']}`; one team and key per "
        "configuration, so caches never share entries.",
        "",
        "## Four configurations, same 1,000 requests",
        "",
        "| Configuration | Requests | Total cost | Per request | vs A | Exact hits "
        "| Semantic hits | On Haiku | p50 latency | Errors |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    baseline: Decimal | None = None
    for config, title in CONFIG_NAMES.items():
        team = by_team.get(f"cd-{config}-main")
        if not team:
            continue
        stats = summarize(team)
        if config == "a":
            baseline = stats["cost"]
        versus = f"{(stats['cost'] / baseline - 1):+.1%}" if baseline and config != "a" else "—"
        lines.append(
            "| "
            + " | ".join(
                [
                    title,
                    str(stats["requests"]),
                    _usd(stats["cost"]),
                    _usd(stats["cost"] / stats["requests"], digits=5),
                    versus,
                    f"{stats['exact_hits']:.1%}",
                    f"{stats['semantic_hits']:.1%}",
                    f"{stats['short']:.1%}",
                    f"{stats['p50_ms']:.0f} ms",
                    str(stats["errors"]),
                ]
            )
            + " |"
        )
    check = _consistency(by_team)
    if check:
        lines += ["", check]

    sensitivity = [
        (name, by_team[f"cd-b-{name}"])
        for name in ("zipf-0", "zipf-0.6", "main", "zipf-1.0", "zipf-1.2")
        if by_team.get(f"cd-b-{name}")
    ]
    if len(sensitivity) > 1:
        lines += [
            "",
            "## Sensitivity: the exact cache at other repetition rates",
            "",
            "Configuration B on workloads drawn with other Zipf exponents. *Without the "
            "cache* is the ledger's cost plus what its hits saved. Exact hits can run a "
            "little above the workload's exact-duplicate rate: a few paraphrases produce "
            "text that was already sent (lowercasing a prompt that is already lowercase).",
            "",
            "| Workload | Zipf s | Exact duplicates | Exact hits | Cost | Without the cache "
            "| Saved |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for name, team in sorted(sensitivity, key=lambda item: rates[item[0]]["zipf_s"]):
            stats = summarize(team)
            uncached = stats["cost"] + stats["saved"]
            saved = stats["saved"] / uncached if uncached else Decimal(0)
            lines.append(
                f"| {name} | {rates[name]['zipf_s']} | {rates[name]['exact_duplicate_rate']:.1%} "
                f"| {stats['exact_hits']:.1%} | {_usd(stats['cost'])} | {_usd(uncached)} "
                f"| {saved:.1%} |"
            )
    lines += [
        "",
        "**What this does not measure:** answer quality. Routing short prompts to Haiku "
        "and answering paraphrases from the semantic cache both change answers; these "
        "numbers say what they cost, not whether the answers were as good.",
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


def summarize(rows: list[dict[str, str]]) -> dict[str, Any]:
    requests = len(rows)
    latencies = [int(row["latency_ms"]) for row in rows]
    return {
        "requests": requests,
        "cost": sum((Decimal(row["cost_usd"]) for row in rows), Decimal(0)),
        "saved": sum((Decimal(row["saved_usd"]) for row in rows), Decimal(0)),
        "exact_hits": _share(rows, lambda row: row["cache_status"] == "exact_hit"),
        "semantic_hits": _share(rows, lambda row: row["cache_status"] == "semantic_hit"),
        "short": _share(rows, lambda row: row["route_rule"] in SHORT_RULES),
        "p50_ms": statistics.median(latencies) if latencies else 0,
        "errors": sum(row["status"] != "ok" for row in rows),
        "estimated": sum(row["cost_estimated"] == "t" for row in rows),
    }


def _consistency(by_team: dict[str, list[dict[str, str]]]) -> str | None:
    """A's cost should equal B's cost plus what B's hits saved: same requests, same tokens."""
    a, b = by_team.get("cd-a-main"), by_team.get("cd-b-main")
    if not a or not b:
        return None
    sa, sb = summarize(a), summarize(b)
    rebuilt = sb["cost"] + sb["saved"]
    return (
        f"Check: A's ledger cost {_usd(sa['cost'])}; B's cost plus what its hits saved "
        f"{_usd(rebuilt)} ({'equal' if rebuilt == sa['cost'] else 'differs'})."
    )


def _share(rows: list[dict[str, str]], predicate: Any) -> float:
    return sum(1 for row in rows if predicate(row)) / len(rows) if rows else 0.0


def _usd(value: Decimal, *, digits: int = 2) -> str:
    return f"${value:,.{digits}f}"


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1:
        print("usage: python -m bench.costdemo.report bench/results/costdemo-<id>", file=sys.stderr)
        return 2
    run_dir = Path(args[0])
    markdown = render(run_dir)
    (run_dir / "report.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
