# Cost demo: costdemo-20261130T222840Z-39b3e8f

- **Command:** `uv run python -m bench.costdemo.run`
- **Code:** git `39b3e8f54db3` (uncommitted changes); started 2026-11-30T22:28:40+00:00
- **Mode:** simulated tokens, real prices. The fake provider answers with as many tokens as the dataset's reference answer (about 4 characters per token) and counts prompt tokens as request bytes / 4; prices are the real rows in `config/pricing/2026-11-27.yaml`. Latencies are the fake's, so only their relative sizes mean anything.
- **Workload:** 1,000 requests sampled from `databricks/databricks-dolly-15k` (revision `bdd27f4d94b9`, CC BY-SA 3.0) with `uv run python -m bench.costdemo.build_workload --seed 42`. Main workload: Zipf s = 0.8, 26.1% exact duplicates, 9.8% paraphrases (lexical), 641 distinct prompts.
- **Routing:** `config/routing.costdemo.yaml`; one team and key per configuration, so caches never share entries.

## Four configurations, same 1,000 requests

| Configuration | Requests | Total cost | Per request | vs A | Exact hits | Semantic hits | On Haiku | p50 latency | Errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A: everything on Sonnet 5.5 | 1000 | $1.27 | $0.00127 | — | 0.0% | 0.0% | 0.0% | 137 ms | 0 |
| B: A + exact cache | 1000 | $0.94 | $0.00094 | -25.8% | 26.2% | 0.0% | 0.0% | 144 ms | 0 |
| C: B + short prompts on Haiku 5.5 | 1000 | $0.31 | $0.00031 | -75.8% | 26.2% | 0.0% | 78.4% | 138 ms | 0 |
| D: C + semantic cache | 1000 | $0.27 | $0.00027 | -78.8% | 25.1% | 7.2% | 78.4% | 144 ms | 0 |

Check: A's ledger cost $1.27; B's cost plus what its hits saved $1.27 (equal).

## Sensitivity: the exact cache at other repetition rates

Configuration B on workloads drawn with other Zipf exponents. *Without the cache* is the ledger's cost plus what its hits saved. Exact hits can run a little above the workload's exact-duplicate rate: a few paraphrases produce text that was already sent (lowercasing a prompt that is already lowercase).

| Workload | Zipf s | Exact duplicates | Exact hits | Cost | Without the cache | Saved |
|---|---:|---:|---:|---:|---:|---:|
| zipf-0 | 0.0 | 7.1% | 7.1% | $1.09 | $1.17 | 6.6% |
| zipf-0.6 | 0.6 | 12.7% | 12.9% | $0.96 | $1.07 | 10.5% |
| main | 0.8 | 26.1% | 26.2% | $0.94 | $1.27 | 25.8% |
| zipf-1.0 | 1.0 | 42.9% | 43.2% | $0.61 | $0.94 | 35.8% |
| zipf-1.2 | 1.2 | 60.0% | 60.3% | $0.43 | $1.13 | 62.5% |

**What this does not measure:** answer quality. Routing short prompts to Haiku and answering paraphrases from the semantic cache both change answers; these numbers say what they cost, not whether the answers were as good.
