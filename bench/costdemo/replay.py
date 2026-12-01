"""Replay one cost-demo workload through the gateway (standard library only).

Runs inside the bench network (``bench/costdemo/run.py`` starts it in a container with
this directory mounted), one request at a time in workload order, so which requests hit
the cache is deterministic. Every request asks for the alias ``smart``; the key's tag
picks the configuration. Prints one JSON line per request.

    python replay.py --base-url http://gateway:8080 --workload main [--simulate] [--limit 50]

The key is read from ``COSTDEMO_KEY``. With ``--simulate`` each request tells the fake
provider how many tokens to answer with (the dataset's reference answer length), via
``provider_options.anthropic.fake``, which the gateway merges into the Anthropic request.
"""

import argparse
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import variants  # type: ignore[import-not-found]  # this directory, mounted

HERE = Path(__file__).resolve().parent
MAX_TOKENS = 1024


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--workload", required=True)
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--limit", type=int, help="only the first N requests (the live pilot)")
    args = parser.parse_args()
    key = os.environ["COSTDEMO_KEY"]

    with gzip.open(HERE / "prompts.jsonl.gz", "rt", encoding="utf-8") as handle:
        prompts = {p["id"]: p for p in map(json.loads, handle)}
    workload = json.loads((HERE / "workloads.json").read_text(encoding="utf-8"))
    sequence = workload["workloads"][args.workload]["requests"][: args.limit]

    for number, (prompt_id, variant) in enumerate(sequence):
        prompt = prompts[prompt_id]
        body: dict[str, object] = {
            "model": "smart",
            "messages": [{"role": "user", "content": variants.apply(prompt["prompt"], variant)}],
            "max_tokens": MAX_TOKENS,
        }
        if args.simulate:
            chunks = min(prompt["reference_tokens"], MAX_TOKENS)
            body["provider_options"] = {"anthropic": {"fake": {"chunks": chunks}}}
        record = _send(args.base_url, key, body)
        record |= {"n": number, "prompt_id": prompt_id, "variant": variant}
        print(json.dumps(record), flush=True)
    return 0


def _send(base_url: str, key: str, body: dict[str, object]) -> dict[str, object]:
    if not base_url.startswith(("http://", "https://")):
        raise SystemExit(f"--base-url must be http(s): {base_url}")
    request = urllib.request.Request(  # noqa: S310 (scheme checked above)
        f"{base_url}/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"authorization": f"Bearer {key}", "content-type": "application/json"},
        method="POST",
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=300) as response:  # noqa: S310
            response.read()
            status, headers = response.status, response.headers
    except urllib.error.HTTPError as exc:
        exc.read()
        status, headers = exc.code, exc.headers
    return {
        "status": status,
        "ms": round((time.perf_counter() - started) * 1000, 1),
        "cache": headers.get("x-switchboard-cache"),
        "model": headers.get("x-switchboard-model"),
        "request_id": headers.get("x-request-id"),
    }


if __name__ == "__main__":
    sys.exit(main())
