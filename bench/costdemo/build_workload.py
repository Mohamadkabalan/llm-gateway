"""Build the cost demo's workload from databricks-dolly-15k (PLAN.md §16.3).

    uv run python -m bench.costdemo.build_workload --seed 42

1. Download dolly-15k at a pinned revision (or read ``--source``) and check its SHA-256.
2. Sample a catalog of 5,000 records with ``--seed``. Dolly's categories give a natural
   mix: short open questions and brainstorming next to long summarization and
   extraction tasks that carry a context passage.
3. For each workload, draw 1,000 requests from the catalog by Zipf rank (weight
   ``1 / rank**s``), which models repeated traffic such as FAQs. ``s = 0`` is uniform.
4. Make 30% of the repeats (requests whose prompt was already sent) lexical paraphrases
   (``variants.py``), for the semantic cache.

Writes ``prompts.jsonl.gz`` (the records the workloads use, with attribution fields)
and ``workloads.json`` (per workload: its parameters, the measured exact-duplicate and
paraphrase rates, and the request sequence as ``[prompt id, variant]`` pairs). Both are
committed, so replays work offline.
"""

import argparse
import gzip
import hashlib
import json
import math
import random
import sys
import urllib.request
from pathlib import Path
from typing import Any

from bench.costdemo import variants

HERE = Path(__file__).resolve().parent
DATASET = "databricks/databricks-dolly-15k"
REVISION = "bdd27f4d94b9c1f951818a7da7fd7aeea5dbff1a"
SHA256 = "2df9083338b4abd6bceb5635764dab5d833b393b55759dffb0959b6fcbf794ec"
URL = f"https://huggingface.co/datasets/{DATASET}/resolve/{REVISION}/databricks-dolly-15k.jsonl"
CATALOG = 5000
REQUESTS = 1000
PARAPHRASE_SHARE = 0.3
# The main workload, then the sensitivity table's repetition levels.
WORKLOADS = {"main": 0.8, "zipf-0": 0.0, "zipf-0.6": 0.6, "zipf-1.0": 1.0, "zipf-1.2": 1.2}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bench.costdemo.build_workload", description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--source", type=Path, help="a local copy of the dataset file")
    parser.add_argument("--out", type=Path, default=HERE)
    args = parser.parse_args(argv)

    raw = args.source.read_bytes() if args.source else _download()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != SHA256:
        print(f"checksum mismatch: {digest} (expected {SHA256})", file=sys.stderr)
        return 1
    records = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    rng = random.Random(args.seed)  # noqa: S311 (sampling, not secrets)
    catalog = rng.sample(range(len(records)), CATALOG)

    workloads: dict[str, Any] = {}
    used: set[int] = set()
    for name, s in WORKLOADS.items():
        sequence = _draw(rng, catalog, s)
        used.update(index for index, _ in sequence)
        workloads[name] = {"zipf_s": s, **_rates(sequence), "requests": sequence}

    prompts = [_prompt(index, records[index]) for index in sorted(used)]
    args.out.mkdir(parents=True, exist_ok=True)
    lines = "".join(json.dumps(prompt, ensure_ascii=False) + "\n" for prompt in prompts)
    (args.out / "prompts.jsonl.gz").write_bytes(gzip.compress(lines.encode(), mtime=0))
    meta = {
        "dataset": DATASET,
        "revision": REVISION,
        "sha256": SHA256,
        "license": "CC BY-SA 3.0",
        "seed": args.seed,
        "catalog": CATALOG,
        "requests": REQUESTS,
        "paraphrase_share_of_repeats": PARAPHRASE_SHARE,
        "command": f"uv run python -m bench.costdemo.build_workload --seed {args.seed}",
    }
    (args.out / "workloads.json").write_text(
        json.dumps({"meta": meta, "workloads": workloads}, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    for name, workload in workloads.items():
        print(
            f"{name}: s={workload['zipf_s']}, {workload['exact_duplicate_rate']:.1%} exact "
            f"duplicates, {workload['paraphrase_rate']:.1%} paraphrases, "
            f"{workload['distinct_prompts']} distinct prompts"
        )
    return 0


def _download() -> bytes:
    request = urllib.request.Request(URL, headers={"user-agent": "switchboard-costdemo"})
    with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310 (fixed https URL)
        data: bytes = response.read()
    return data


def _draw(rng: random.Random, catalog: list[int], s: float) -> list[list[int]]:
    """``[record index, variant]`` per request; a repeat is a paraphrase 30% of the time."""
    ranked = catalog[:]
    rng.shuffle(ranked)  # rank 1 is a random record, not the first one sampled
    weights = [1 / (rank**s) for rank in range(1, len(ranked) + 1)]
    seen: set[int] = set()
    sequence = []
    for index in rng.choices(ranked, weights=weights, k=REQUESTS):
        variant = 0
        if index in seen and rng.random() < PARAPHRASE_SHARE:
            variant = rng.randint(1, variants.VARIANTS)
        seen.add(index)
        sequence.append([index, variant])
    return sequence


def _rates(sequence: list[list[int]]) -> dict[str, Any]:
    """Exact duplicates: requests identical to an earlier one (an exact cache's ceiling)."""
    seen: set[tuple[int, int]] = set()
    duplicates = paraphrases = 0
    for index, variant in sequence:
        key = (index, variant)
        duplicates += key in seen
        paraphrases += variant != 0 and key not in seen
        seen.add(key)
    return {
        "exact_duplicate_rate": duplicates / len(sequence),
        "paraphrase_rate": paraphrases / len(sequence),
        "distinct_prompts": len({index for index, _ in sequence}),
    }


def _prompt(index: int, record: dict[str, str]) -> dict[str, Any]:
    context = record.get("context", "").strip()
    instruction = record["instruction"].strip()
    text = f"{context}\n\n{instruction}" if context else instruction
    return {
        "id": index,  # the record's line number in the dataset file
        "category": record["category"],
        "prompt": text,
        # Simulated answer length: the reference answer at about 4 characters per token.
        "reference_tokens": max(1, math.ceil(len(record["response"]) / 4)),
    }


if __name__ == "__main__":
    sys.exit(main())
