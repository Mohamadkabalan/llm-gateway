# 0007: pgvector for the semantic cache

- **Status:** accepted
- **Date:** 2026-11-28

## Context

The semantic cache (PLAN.md §6) answers a request from an earlier one whose conversation
matches exactly and whose final user turn is close in meaning. A lookup is therefore a
nearest-neighbour search with an exact-match filter on `(scope, context_fp)`: the team,
plus a hash of everything but the final turn's content.

The filter selectivity varies widely:

- **First-turn questions.** These have the same system prompt and differ only in the
  question, so they share one fingerprint per team and system prompt. That group can be
  large, and it is the case the semantic cache exists for.
- **Later turns.** These carry their whole history in the fingerprint, so their groups
  are tiny.

The options were a dedicated vector database (Qdrant, Weaviate, Redis vector search) or
pgvector in the Postgres the gateway already runs.

## Decision

Use pgvector in the existing Postgres (`migrations/0002_semantic_cache.sql`):

- **Schema.** One table, `semantic_cache`. It has an HNSW index on the embedding with
  `vector_cosine_ops`, a B-tree on `(scope, context_fp)`, and one on `expires_at` for
  the purge.
- **Iterative scans.** Lookups run with `SET LOCAL hnsw.iterative_scan = relaxed_order`.
  Iterative index scans were added in pgvector 0.8.0, and compose pins 0.8.7, checked
  against the pgvector changelog on 2026-11-28. Without them, HNSW returns the
  `ef_search` nearest rows and the filter is applied afterwards, which can leave nothing
  for a selective filter. With them, the scan continues until enough rows pass the
  filter, up to `hnsw.max_scan_tuples` (20,000 by default).
- **Exact ordering.** Relaxed order can return rows slightly out of order. The query
  therefore takes the four nearest inside a `MATERIALIZED` CTE and re-sorts them with
  `ORDER BY distance + 0`, which is the pattern in pgvector's README. The `+ 0` is
  needed on Postgres 17 and later.
- **Planner choice.** For a small group the planner can use the B-tree instead and sort
  the group exactly, which is also correct.
- **Size limit.** HNSW indexes `vector` columns up to 2,000 dimensions. The configured
  size (`SWITCHBOARD_SEMANTIC_CACHE_DIMENSIONS`, default 1536) is capped there.
- **Interface.** The store sits behind a small interface (`cache/semantic.py`), with a
  brute-force in-memory implementation for tests and for gateways without a database.

## Consequences

- **No new service.** There is no new service to deploy, back up or secure. Entries
  are filtered by tenant in the same SQL as the search, and the table is in the same
  backups as the ledger.
- **Shared load.** Postgres now serves lookups on the request path, bounded by the
  route's `lookup_timeout`, and runs a purge every 5 minutes. On a busy gateway,
  semantic lookups compete with the usage writer for the pool (10 connections).
- **Fixed dimension.** The vector column has a fixed size. Changing the embedding model
  to one of another size needs `switchboard semantic-cache reset`, which empties the
  cache.
- **Revisit when:**
  - the lookup p99 in `switchboard_cache_hit_duration_seconds{tier="semantic"}`, or the
    miss path's added latency, stops fitting inside the overhead budget;
  - the table grows past what one Postgres serves comfortably.

  A dedicated vector store behind the same interface is the next step, or partitioning
  by scope.
