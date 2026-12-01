# Gateway profile: profile-20261130T235059Z-39b3e8f

- **Command:** `uv run python -m bench.run --levels 200 --reps 1 --warmup 10 --duration 40 --paths openai --profile`
- **Code:** git `39b3e8f54db3` (uncommitted changes); started 2026-11-30T23:50:59+00:00
- **Machine:** Intel(R) Core(TM) i7-10510U CPU @ 1.80GHz, 8 logical CPUs, 15.5 GiB; kernel 6.6.87.2-microsoft-standard-WSL2 (WSL2); Docker 29.0.1 (Docker Desktop)
- **Load average at start:** 3.08, 5.02, 5.91; 12 unrelated containers running
- **CPU pinning:** gateway 0,1, fake-provider 2,3, k6 4-7, fake_workers 2
- **Upstream (fake provider profile):** `ttft_ms: 300, interval_ms: 20, chunks: 100`
- **Load:** closed model, 1 repetition(s) per level, 10 s warm-up (discarded) + 40 s measured, prompt ≈ 500 tokens, unique per request
- **Tracing:** on, 10% of requests sampled, exported to Tempo (production default)

## Added latency (gateway minus direct, client side)

Median over repetitions of each percentile, gateway minus direct. k6 measures whole milliseconds.

| Upstream | Streams | TTFT p50 | TTFT p95 | TTFT p99 | Stream p50 | Stream p99 | Gateway failed | Direct failed |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| openai | 200 | +3449 ms | +4405 ms | +5559 ms | +3457 ms | +5633 ms | 0/1423 | 0/3400 |

**Decision gate (ADR-0001):** the target is p99 added TTFT ≤ 25 ms at 200 streams (OpenAI path). This run measured +5559 ms, over the target.

## Gateway internal overhead (server side)

From the gateway's `switchboard_gateway_overhead_seconds` histogram over the measured window, bucket-interpolated. `pre_upstream`: request received → upstream request sent. `first_chunk_forward`: first content bytes read from upstream → first chunk written to the client.

| Upstream | Streams | pre_upstream p50 | p99 | first_chunk_forward p50 | p99 | Samples |
|---|---:|---:|---:|---:|---:|---:|
| openai | 200 | 49.60 ms | 250.00 ms | 0.55 ms | 7.33 ms | 1535 |

## Throughput and resources (measured window)

CPU is `docker stats` percent of one CPU (100% = one logical CPU busy); memory is the container's peak.

| Upstream | Streams | Target | Completed/s | Gateway CPU mean / max | Gateway mem max | Fake CPU max | k6 CPU max |
|---|---:|---|---:|---:|---:|---:|---:|
| openai | 200 | direct | 77.9 | n/a | n/a | 192% | 131% |
| openai | 200 | gateway | 30.3 | 110% / 210% | 110 MiB | 154% | 74% |

## Every run

| Run | Completed | Failed | TTFT p50 | p95 | p99 | max | Stream p50 | p99 | Load avg before → after |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| openai-direct-200-r1 | 3400 | 0 | 312 ms | 432 ms | 514 ms | 583 ms | 2296 ms | 2488 ms | 6.0 → 5.9 |
| openai-gateway-200-r1 | 1423 | 0 | 3761 ms | 4837 ms | 6073 ms | 6155 ms | 5753 ms | 8121 ms | 5.3 → 6.5 |
