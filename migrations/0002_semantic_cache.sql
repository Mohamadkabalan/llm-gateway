-- Phase 5: the semantic cache (PLAN.md §6, §9.1; ADR-0007).
-- Applied by `switchboard migrate`; never edit a migration after it has been applied.
--
-- The vector size (1536) must equal SWITCHBOARD_SEMANTIC_CACHE_DIMENSIONS. To use
-- another size, run `switchboard semantic-cache reset`, which recreates this table with
-- the configured size (the cache is emptied; nothing else references it).

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE semantic_cache (
  id          bigserial PRIMARY KEY,
  scope       text NOT NULL,                  -- t:<team id> | k:<key id> | g
  context_fp  bytea NOT NULL,                 -- SHA-256 of the request minus the final turn's content
  target      text NOT NULL,                  -- the primary target it was routed to
  embedding   vector(1536) NOT NULL,          -- of the final user turn
  response    bytea NOT NULL,                 -- zstd JSON, the same format as the exact cache
  cost_usd    numeric(18,9) NOT NULL,         -- the original call's cost: what a hit saves
  created_at  timestamptz NOT NULL DEFAULT now(),
  expires_at  timestamptz NOT NULL,
  hit_count   integer NOT NULL DEFAULT 0
);

-- Nearest neighbours by cosine distance. Lookups filter by (scope, context_fp) and use
-- iterative index scans (pgvector >= 0.8.0), so the filter does not starve the search.
CREATE INDEX semantic_cache_embedding ON semantic_cache USING hnsw (embedding vector_cosine_ops);
CREATE INDEX semantic_cache_context ON semantic_cache (scope, context_fp);
CREATE INDEX semantic_cache_expiry ON semantic_cache (expires_at);
