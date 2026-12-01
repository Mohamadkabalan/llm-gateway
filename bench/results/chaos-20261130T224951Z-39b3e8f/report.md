# Chaos: chaos-20261130T224951Z-39b3e8f

- **Command:** `uv run python -m bench.chaos`
- **Code:** git `39b3e8f54db3` (uncommitted changes); started 2026-11-30T22:49:51+00:00
- **Machine:** Intel(R) Core(TM) i7-10510U CPU @ 1.80GHz, 8 logical CPUs; load average at start 2.44, 4.35, 6.37; 12 unrelated containers running
- **Load:** 100 concurrent streams for 360 s; the fault at 120 s, healed at 240 s; a client that gets an error waits 1 s before its next request
- **Routing:** `config/routing.chaos.yaml` (alias `smart` with fallback, `smart-nofallback` without); upstream profile `config/fake/chaos.yaml`

## Results

Success rate and p95 time to first token by phase. *Before*: requests that ended before the fault. *During*: every other request that started before the heal, including streams the fault cut off. *After*: requests that started after the heal.

| Scenario | Fallback | Requests | Success before | during | after | p95 TTFT before | during | after | Fallbacks | Breaker opened | Breaker closed |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| kill | on | 13019 | 100.0% | 98.9% | 100.0% | 1680 ms | 2442 ms | 1763 ms | 8212 | 16 s after the fault | 111 s after the heal |
| kill | off | 25841 | 100.0% | 0.1% | 6.9% | 1895 ms | 317 ms | 1017 ms | 0 | 16 s after the fault | 111 s after the heal |
| degrade | on | 13454 | 100.0% | 100.0% | 100.0% | 1779 ms | 3363 ms | 1271 ms | 8602 | 20 s after the fault | 111 s after the heal |
| degrade | off | 25335 | 100.0% | 1.4% | 5.1% | 1567 ms | 1645 ms | 1525 ms | 0 | 19 s after the fault | 109 s after the heal |

Breaker times are the first sample showing the primary's breaker open after the fault, and the first showing it closed again after the heal (1 s sampling). Each failed half-open probe doubles the breaker's cooldown, up to `max_cooldown` (30 s, 60 s, 120 s with this config), so a primary that stays down through several probes is retried only when the latest cooldown ends: without a fallback, clients keep getting errors until then, even though the provider has recovered.
