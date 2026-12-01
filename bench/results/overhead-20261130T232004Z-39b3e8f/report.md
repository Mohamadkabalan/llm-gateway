# Gateway overhead: overhead-20261130T232004Z-39b3e8f

- **Command:** `uv run python -m bench.run --levels 50,200,500 --reps 1 --warmup 10 --duration 60`
- **Code:** git `39b3e8f54db3` (uncommitted changes); started 2026-11-30T23:20:04+00:00
- **Machine:** Intel(R) Core(TM) i7-10510U CPU @ 1.80GHz, 8 logical CPUs, 15.5 GiB; kernel 6.6.87.2-microsoft-standard-WSL2 (WSL2); Docker 29.0.1 (Docker Desktop)
- **Load average at start:** 3.03, 5.64, 6.67; 12 unrelated containers running
- **CPU pinning:** gateway 0,1, fake-provider 2,3, k6 4-7, fake_workers 2
- **Upstream (fake provider profile):** `ttft_ms: 300, interval_ms: 20, chunks: 100`
- **Load:** closed model, 1 repetition(s) per level, 10 s warm-up (discarded) + 60 s measured, prompt ≈ 500 tokens, unique per request
- **Tracing:** on, 10% of requests sampled, exported to Tempo (production default)

## Added latency (gateway minus direct, client side)

Median over repetitions of each percentile, gateway minus direct. k6 measures whole milliseconds.

| Upstream | Streams | TTFT p50 | TTFT p95 | TTFT p99 | Stream p50 | Stream p99 | Gateway failed | Direct failed |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| openai | 50 | +29 ms | +444 ms | +807 ms | +32 ms | +816 ms | 0/1244 | 0/1300 |
| openai | 200 | +3168 ms | +4376 ms | +4624 ms | +3194 ms | +4578 ms | 0/2208 | 0/5110 |
| openai | 500 | +10012 ms | +11239 ms | +11346 ms | +9999 ms | +11419 ms | 0/2292 | 0/11073 |
| anthropic | 50 | +64 ms | +551 ms | +679 ms | +64 ms | +672 ms | 0/1252 | 0/1300 |
| anthropic | 200 | +3695 ms | +4782 ms | +5905 ms | +3740 ms | +6304 ms | 0/1982 | 0/5001 |
| anthropic | 500 | +15069 ms | +19531 ms | +20214 ms | +14935 ms | +20270 ms | 0/1725 | 0/10543 |

**Decision gate (ADR-0001):** the target is p99 added TTFT ≤ 25 ms at 200 streams (OpenAI path). This run measured +4624 ms, over the target.

## Gateway internal overhead (server side)

From the gateway's `switchboard_gateway_overhead_seconds` histogram over the measured window, bucket-interpolated. `pre_upstream`: request received → upstream request sent. `first_chunk_forward`: first content bytes read from upstream → first chunk written to the client.

| Upstream | Streams | pre_upstream p50 | p99 | first_chunk_forward p50 | p99 | Samples |
|---|---:|---:|---:|---:|---:|---:|
| openai | 50 | 9.37 ms | 212.94 ms | 0.51 ms | 11.06 ms | 1260 |
| openai | 200 | 40.00 ms | 250.00 ms | 0.49 ms | 5.29 ms | 2395 |
| openai | 500 | 31.51 ms | 250.00 ms | 0.48 ms | 10.73 ms | 2792 |
| anthropic | 50 | 13.91 ms | 231.45 ms | 0.51 ms | 10.83 ms | 1252 |
| anthropic | 200 | 37.81 ms | 250.00 ms | 0.50 ms | 11.59 ms | 2180 |
| anthropic | 500 | 64.09 ms | 250.00 ms | 0.58 ms | 14.19 ms | 2507 |

## Throughput and resources (measured window)

CPU is `docker stats` percent of one CPU (100% = one logical CPU busy); memory is the container's peak.

| Upstream | Streams | Target | Completed/s | Gateway CPU mean / max | Gateway mem max | Fake CPU max | k6 CPU max |
|---|---:|---|---:|---:|---:|---:|---:|
| openai | 50 | direct | 19.7 | n/a | n/a | 134% | 60% |
| openai | 50 | gateway | 18.7 | 87% / 198% | 101 MiB | 143% | 62% |
| openai | 200 | direct | 77.6 | n/a | n/a | 214% | 137% |
| openai | 200 | gateway | 31.2 | 106% / 204% | 111 MiB | 161% | 78% |
| openai | 500 | direct | 169.3 | n/a | n/a | 215% | 181% |
| openai | 500 | gateway | 29.2 | 106% / 199% | 150 MiB | 167% | 92% |
| anthropic | 50 | direct | 20.1 | n/a | n/a | 147% | 57% |
| anthropic | 50 | gateway | 19.5 | 95% / 196% | 138 MiB | 145% | 61% |
| anthropic | 200 | direct | 76.6 | n/a | n/a | 240% | 175% |
| anthropic | 200 | gateway | 28.6 | 114% / 219% | 137 MiB | 191% | 82% |
| anthropic | 500 | direct | 158.7 | n/a | n/a | 235% | 193% |
| anthropic | 500 | gateway | 21.1 | 117% / 238% | 146 MiB | 178% | 114% |

## Every run

| Run | Completed | Failed | TTFT p50 | p95 | p99 | max | Stream p50 | p99 | Load avg before → after |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| openai-direct-50-r1 | 1300 | 0 | 305 ms | 332 ms | 350 ms | 393 ms | 2285 ms | 2349 ms | 5.6 → 3.8 |
| openai-gateway-50-r1 | 1244 | 0 | 334 ms | 776 ms | 1157 ms | 1269 ms | 2317 ms | 3165 ms | 3.3 → 5.0 |
| openai-direct-200-r1 | 5110 | 0 | 314 ms | 444 ms | 534 ms | 769 ms | 2299 ms | 2517 ms | 4.9 → 6.9 |
| openai-gateway-200-r1 | 2208 | 0 | 3482 ms | 4820 ms | 5158 ms | 5915 ms | 5492 ms | 7095 ms | 6.0 → 6.6 |
| openai-direct-500-r1 | 11073 | 0 | 655 ms | 1281 ms | 1702 ms | 2179 ms | 2644 ms | 3675 ms | 5.9 → 7.5 |
| openai-gateway-500-r1 | 2292 | 0 | 10666 ms | 12520 ms | 13048 ms | 13302 ms | 12643 ms | 15094 ms | 6.5 → 7.0 |
| anthropic-direct-50-r1 | 1300 | 0 | 303 ms | 326 ms | 351 ms | 380 ms | 2283 ms | 2339 ms | 6.3 → 3.6 |
| anthropic-gateway-50-r1 | 1252 | 0 | 368 ms | 877 ms | 1030 ms | 1136 ms | 2347 ms | 3011 ms | 3.3 → 5.1 |
| anthropic-direct-200-r1 | 5001 | 0 | 350 ms | 624 ms | 985 ms | 2702 ms | 2344 ms | 2843 ms | 4.4 → 8.1 |
| anthropic-gateway-200-r1 | 1982 | 0 | 4045 ms | 5406 ms | 6890 ms | 7210 ms | 6084 ms | 9147 ms | 6.9 → 8.3 |
| anthropic-direct-500-r1 | 10543 | 0 | 709 ms | 1669 ms | 2273 ms | 2913 ms | 2767 ms | 4244 ms | 7.3 → 8.3 |
| anthropic-gateway-500-r1 | 1725 | 0 | 15778 ms | 21200 ms | 22487 ms | 22768 ms | 17702 ms | 24514 ms | 7.7 → 7.2 |
