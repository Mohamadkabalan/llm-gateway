# Gateway capacity: capacity-20261130T233915Z-39b3e8f

- **Command:** `uv run python -m bench.run --mode capacity --reps 1 --warmup 15 --duration 60`
- **Code:** git `39b3e8f54db3` (uncommitted changes); started 2026-11-30T23:39:15+00:00
- **Machine:** Intel(R) Core(TM) i7-10510U CPU @ 1.80GHz, 8 logical CPUs, 15.5 GiB; kernel 6.6.87.2-microsoft-standard-WSL2 (WSL2); Docker 29.0.1 (Docker Desktop)
- **Load average at start:** 7.74, 7.07, 6.69; 12 unrelated containers running
- **CPU pinning:** gateway 0,1, fake-provider 2,3, k6 4-7, fake_workers 2
- **Upstream (fake provider profile):** `ttft_ms: 300, interval_ms: 20, chunks: 100`
- **Load:** open model (constant arrival rate, stepped up until the gateway fails), 15 s warm-up (discarded) + 60 s measured, prompt ≈ 500 tokens, unique per request
- **Tracing:** on, 10% of requests sampled, exported to Tempo (production default)

## Capacity (open model)

A rate passes when the gateway's p99 TTFT is within 25 ms of the direct baseline's at the same rate, under 0.1% of its requests fail, and k6 dropped none. Each path stops at its first failing rate.

| Upstream | New streams/s | Gateway completed/s | Direct completed/s | Added TTFT p50 | Added TTFT p99 | Gateway failed | Dropped | Result |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| openai | 20 | 18.8 | 18.2 | +53 ms | +656 ms | 0/1201 | 0 | **fail:** p99 TTFT +656 ms over direct |
| anthropic | 20 | 19.0 | 18.2 | +10 ms | +490 ms | 0/1201 | 0 | **fail:** p99 TTFT +490 ms over direct |

- **OpenAI-format upstream (pass-through):** highest passing rate below the lowest rate tried.
- **Anthropic-format upstream (translation):** highest passing rate below the lowest rate tried.

## Every run

| Run | Completed | Failed | TTFT p50 | p95 | p99 | max | Stream p50 | p99 | Load avg before → after |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| openai-direct-20rps-r1 | 1201 | 0 | 303 ms | 315 ms | 338 ms | 364 ms | 2283 ms | 2309 ms | 8.3 → 4.7 |
| openai-gateway-20rps-r1 | 1201 | 0 | 356 ms | 823 ms | 994 ms | 1137 ms | 2332 ms | 2933 ms | 4.7 → 7.6 |
| anthropic-direct-20rps-r1 | 1200 | 0 | 303 ms | 317 ms | 353 ms | 446 ms | 2283 ms | 2331 ms | 6.5 → 7.2 |
| anthropic-gateway-20rps-r1 | 1201 | 0 | 313 ms | 503 ms | 843 ms | 979 ms | 2291 ms | 2731 ms | 6.4 → 3.8 |
