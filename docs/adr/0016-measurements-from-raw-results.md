# 0016: Published numbers are generated from raw results, and say when they are noisy

- **Status:** accepted
- **Date:** 2026-11-30

## Context

Phase 8 publishes three kinds of measurement:

- gateway-added latency and capacity (§16.1);
- fallback under failure (§16.2);
- the cost of 1,000 requests under four configurations (§16.3).

The plan's acceptance criterion is that every number in the docs traces to a file under
`bench/results/` and the command that produced it.

Two facts shape how that can be honest:

- **The machine is a shared laptop.** All runs so far had a load average between 4 and
  14, with 12–21 unrelated containers running. The Phase 1 notes record how that
  invalidated the first latency run: the direct baseline itself missed its configured
  first-token delay by up to 8x.
- **Real spend needs approval.** Real provider calls for the cost demo spend money,
  which needs your approval (§20). There are no provider keys in this environment.

## Decision

- **Runners write raw files and a manifest; generators write everything else.**
  - Each runner (`bench/run.py`, `bench/chaos.py`, `bench/costdemo/run.py`) writes raw
    files and a `manifest.json`: environment, git SHA, load average, other containers,
    every command.
  - Reports, the charts (plain SVG, no plotting dependency), `docs/BENCHMARKS.md` and the
    README's headline block are generated from those files only
    (`make benchmarks-doc`).
  - Published runs are committed. `scratch-*` runs are not.
- **Noisy runs are flagged by rule, not judgement.** The generator flags a run when:
  - the load average at its start was above 1;
  - unrelated containers were running;
  - for latency runs, the direct baseline's p50 TTFT missed the fake provider's setting
    by more than 10%.

  A flagged run is still published, marked † in the README and noted in BENCHMARKS.md.
  It shows the harness working, not a performance claim.
- **The cost demo has a simulated mode that is the default.**
  - The fake provider answers with the dataset's reference-answer length and is called
    through the real Anthropic translation.
  - The real price table prices it, and the gateway's own ledger counts it.
  - The ledger has a built-in check: configuration A's cost equals configuration B's
    cost plus what B's hits saved.
  - `make cost-demo-live` runs the same configurations against real providers only
    after a 50-request pilot prices the run and `APPROVE_USD` covers the projection.
    Each team has a hard budget as a second stop.
- **The chaos test measures relative behaviour,** fallback on against fallback off on
  the same machine. Its success rates hold up better on a busy machine than absolute
  latencies do. It is still flagged when the machine was busy.

## Consequences

- No number is typed by hand. Rerunning on a quiet machine and running
  `make benchmarks-doc` replaces every table, chart and headline at once.
- The published latency numbers are flagged noisy until someone runs `make bench` on a
  quiet machine or a dedicated VM. The ADR-0001 decision gate stays open until then.
- Simulated cost numbers depend on two approximations:
  - output length is the reference answer's length, the same for Sonnet and Haiku;
  - prompt tokens are request bytes / 4.

  They show what caching and routing save on a realistic mix, not what a given model
  would have written. Answer quality is not measured at all.
- The semantic-cache configuration uses lexical paraphrases and a bag-of-words
  embedding, so its hit rate is illustrative.
