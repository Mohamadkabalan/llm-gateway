# Caching

Switchboard can answer a chat completion from a cache instead of calling a provider.
It has two tiers, both configured per route in `config/routing.yaml`:

- **Exact** (Redis): the same request, after normalization, gets the same answer.
- **Semantic** (pgvector, opt-in): a request whose conversation matches exactly, and
  whose final user turn means nearly the same thing, gets the earlier answer.

Caching is off unless a route turns it on. Entries are per team by default, so one
team's answers never reach another. Embeddings are never cached.

## Where it runs

A cached request still goes through authentication, routing, rate limits and budget
admission, so a key that is over its limit cannot use the cache to get around it. Then:

1. **Exact lookup.** One Redis `GET`.
2. **Semantic lookup**, if the route has it: the final user turn is embedded through the
   route's embedding alias, and pgvector is searched for an entry with the same context
   fingerprint whose embedding is close enough.
3. **Hit:** the answer is replayed and nothing is sent upstream. **Miss:** the request
   is served as usual, and a complete answer is stored in both tiers in the
   background, after the response.

The cache never fails a request. If Redis, Postgres or the embedding call fails, the
request is served uncached. The failure is counted in
`switchboard_cache_lookups_total{result="error"}` and
`switchboard_degraded_total{subsystem="cache"}`, with at most one warning a minute in
the log.

## Configuration

```yaml
aliases:
  smart:
    targets: [{ model: anthropic/claude-sonnet-5-5 }]
    cache: { exact: { ttl: 1h } }
  support-bot:
    targets: [{ model: anthropic/claude-haiku-5-5 }]
    cache:
      scope: team                  # team (default) | key | global
      exact: { ttl: 1h }
      semantic:
        embedding: embed-default   # an embedding alias or model
        threshold: 0.95            # minimum cosine similarity (0–1]
        ttl: 24h
        lookup_timeout: 2s         # embedding + search; past it, a miss
      cache_tool_calls: false      # also cache answers that end in tool calls

rules:
  - name: fresh-answers-for-tagged
    when: { tags_any: [no-cache] }
    use: { alias: smart, cache: {} }     # `cache: {}` turns caching off
```

| Field | Default | Meaning |
|---|---|---|
| `scope` | `team` | Who shares entries. `key` keeps every key separate. `global` shares across teams and logs a warning at load. |
| `exact.ttl` | `1h` | How long an exact entry lives in Redis. |
| `semantic.embedding` | (required) | The alias or model that embeds the final user turn. It must be an embedding model. |
| `semantic.threshold` | `0.95` | Minimum cosine similarity for a hit. |
| `semantic.ttl` | `24h` | How long a semantic entry lives. |
| `semantic.lookup_timeout` | `2s` | Budget for the embedding call plus the search. |
| `cache_tool_calls` | `false` | Cache answers whose `finish_reason` is `tool_calls`. |

`cache` can be set on an alias, on an inline rule route, or on a rule that names an
alias, in which case it replaces that alias's policy. Validation reports an unknown or
non-embedding `semantic.embedding`, and `cache` on an embedding route, with the YAML
line, like every other config error.

The shipped config caches `smart` and `fast` (exact, 1 hour). The local stack adds
`fake-cached` (exact) and `fake-semantic` (exact plus semantic through `fake-embed`),
which need no keys.

## What counts as the same request

The exact key is the SHA-256 of the scope, the **primary target** and a canonical form
of the request:

- **Ignored:** fields that do not change the answer. These are `model` (the routing
  target is keyed instead), `stream`, `stream_options`, `user`, `metadata`, `store`,
  `safety_identifier`, `prompt_cache_key`, `prompt_cache_retention` and `service_tier`.
- **Defaults made explicit:**
  - `temperature` and `top_p` default to 1, and the penalties to 0.
  - The output limit is `max_completion_tokens`, else `max_tokens`, else the target's
    configured default.
  - With tools, `tool_choice` defaults to `"auto"` and `parallel_tool_calls` to `true`.
  - Without tools, both tool settings are ignored.
- **Equivalent shapes unified:**
  - `stop: "x"` is the same as `stop: ["x"]`.
  - A content list holding one text part is the same as that text.
  - `response_format: {"type": "text"}` is the same as no format.
  - A field set to `null` is the same as a missing field.
  - `1` and `1.0` are the same number.

Everything else is part of the key: every message, the tools, the response format and
unknown fields such as `provider_options`. Any change that might change the answer
therefore misses.

The primary target, not the alias, is in the key. With a weighted A/B split, each
primary keeps its own entries, so a cached answer always comes from the model the split
picked. An answer served by a fallback is stored under the primary's key.

### Semantic matching

A semantic hit needs both of these:

- **The same context fingerprint.** This is the canonical request without the final
  turn's content: the same scope, target, system prompt, earlier turns, tools, response
  format and parameters.
- **A close final user turn.** Its embedding must be within `threshold` cosine
  similarity of the stored one.

A different system prompt or conversation state is never matched. The semantic tier is
skipped (`result="skipped"`) when the final turn is not a user turn made only of text,
for example when it holds images or is a tool result.

The lookup's embedding is reused to store the answer on a miss, so each request makes at
most one embedding call. That call goes through the normal executor (retries, fallbacks,
breakers), and its cost is added to the request's `cost_usd`. A semantic lookup is not
free, and the ledger says so.

## What is stored

Only complete answers are stored:

- `finish_reason` must be `stop`, or `tool_calls` when the route sets
  `cache_tool_calls`.
- **Never stored:** errors, answers truncated by `length`, `content_filter`, refusals,
  empty answers, streams interrupted by a failure or a client disconnect, and requests
  with `Cache-Control: no-store`.
- `n > 1` is refused before routing (the gateway serves one choice), so it never
  reaches the cache.
- With hedging, only the winner's answer is stored. The loser is cancelled.

An entry holds:

- the answer: text or tool calls, and the finish reason;
- the usage the provider reported;
- the original call's cost;
- the routing target, and the model name the response reported;
- when it was produced.

It is stored as zstd-compressed JSON. Redis keys are `sb:cache:{scope}:{sha256}`, with
the route's TTL.

## Responses from the cache

A hit is replayed through the same encoder as an upstream answer:

- A streaming request gets `chat.completion.chunk` events, all at once with no
  artificial delay: the role chunk, the content, any tool calls, the finish chunk, the
  usage chunk if `stream_options.include_usage` is set, and `[DONE]`.
- A non-streaming request gets one `chat.completion`.

`stream` is not part of the key, so a streamed answer can serve a non-streaming request
and the other way round.

The completion `id` and `created` are new. `model`, the content, the finish reason and
`usage` are the original answer's. Usage is reported as the provider reported it, so a
client gets the same body for the same request. What the gateway charged for the hit
(nothing) is in the ledger.

| Header | On |
|---|---|
| `x-switchboard-cache` | `HIT`, `SEMANTIC_HIT`, `MISS` or `BYPASS`. Not sent when the route has no cache. |
| `age` | Hits: seconds since the answer was produced. |
| `x-switchboard-provider`, `x-switchboard-model` | Hits: what produced the answer. |
| `x-switchboard-attempts` | `0` on a hit. |

`BYPASS` means no tier was read: the client asked for that, or the store was
unavailable. On a streaming request that is still waiting for its first token after
`keepalive_after`, the headers go out early (see [Keep-alive](ROUTING.md#keep-alive)),
and `x-switchboard-cache` goes with the other routing headers that are not sent.

## Client controls

`Cache-Control` on the request:

| Directive | Effect |
|---|---|
| `no-cache` | Skip the read, but store the new answer (a refresh). |
| `no-store` | Neither read nor store. |
| `max-age=N` | Accept only entries at most N seconds old. `max-age=0` acts as a refresh. |

## Accounting

Each request's `usage_events` row records `cache_status`: `miss`, `exact_hit`,
`semantic_hit`, `bypass`, or `disabled` when the route has no cache.

- **Hits** cost `0`, plus the embedding on a semantic hit. Their token columns are
  empty, and `saved_usd` holds the original answer's cost. The cost demo adds up
  `saved_usd`.
- **Budgets.** A hit settles its reservation at zero cost. The TPM charged at
  admission is refunded, apart from the embedding's tokens.
- **Metrics.** `switchboard_cost_usd_total` counts nothing for a hit, and
  `switchboard_cache_saved_usd_total{team}` counts the saving.

## Storage and operations

- **Redis.** The exact tier uses the gateway's Redis. Without Redis configured, each
  replica keeps an in-process LRU of 10,000 entries instead. That is correct, but every
  replica has its own cache.
- **Postgres and pgvector.** The semantic tier uses the `semantic_cache` table
  (`migrations/0002_semantic_cache.sql`). It has an HNSW index on the embedding (cosine
  distance) and a B-tree on `(scope, context_fp)`. Without a database, each replica
  keeps an in-memory store instead.
- **How a lookup searches.** A lookup filters on scope and fingerprint inside the
  vector search, with `hnsw.iterative_scan = relaxed_order`, which pgvector has had
  since 0.8.0. The compose image is pgvector 0.8.7. A selective filter then still finds
  the nearest matching rows, instead of an empty first page of nearest non-matching
  ones. The four nearest are re-sorted in a materialized CTE, as pgvector's README
  recommends for relaxed order. See ADR-0007.
- **Expiry.** Expired rows are invisible to lookups. Each gateway deletes them in
  batches every 5 minutes. Each hit increments the row's `hit_count`.
- **Dimensions.** `SWITCHBOARD_SEMANTIC_CACHE_DIMENSIONS` is the embedding size (default
  1536, at most 2,000, pgvector's HNSW limit for `vector`). Embedding requests ask for
  that many dimensions, and an answer of any other size is a lookup error. The table's
  column has a fixed size, so changing the setting needs:

  ```bash
  switchboard semantic-cache reset --yes   # drops and recreates the table; restart gateways
  ```

  A gateway that finds the table at another size logs
  `cache.semantic_dimensions_mismatch` once and treats every semantic lookup as an
  error until the reset.

## Metrics

| Metric | Labels |
|---|---|
| `switchboard_cache_lookups_total` | `tier` (exact, semantic), `result`: hit, miss, stale (older than `max-age`), skipped, error |
| `switchboard_cache_writes_total` | `tier`, `result`: stored, error |
| `switchboard_cache_saved_usd_total` | `team` |
| `switchboard_cache_semantic_similarity` (histogram) | the nearest candidate's similarity per lookup, hit or not: use it to pick a threshold |
| `switchboard_cache_hit_duration_seconds` (histogram) | `tier` |
| `switchboard_requests_total` | gains a `cache` label: hit, semantic_hit, miss, bypass, disabled |

A hit is counted in `switchboard_requests_total` under the model that produced the
answer. It is left out of `switchboard_request_duration_seconds` and
`switchboard_ttft_seconds`, so cache hits do not make a provider look faster.

## Try it locally

```bash
make up
export KEY="$(grep '^SWITCHBOARD_DEMO_KEY=' .env | cut -d= -f2-)"
ask() {
  curl -s -o /dev/null -D - http://127.0.0.1:7080/v1/chat/completions \
    -H "authorization: Bearer $KEY" -H 'content-type: application/json' "${@:2}" \
    -d "{\"model\": \"fake-semantic\", \"messages\": [{\"role\": \"user\", \"content\": \"$1\"}]}" \
    | grep -i '^x-switchboard-cache\|^age'
}
ask "hello"                              # MISS
ask "hello"                              # HIT, with an age
ask "hello" -H 'cache-control: no-cache' # BYPASS (and refreshed)
# The fake embeds "@angle:<degrees> ..." at that angle: similarity is cos(difference).
ask "@angle:0 weather in Paris?"         # MISS
ask "@angle:10 Paris weather today?"     # SEMANTIC_HIT (cos 10° ≈ 0.985)
ask "@angle:30 Paris next week?"         # MISS (cos 30° ≈ 0.866 < 0.95)
```

## Known gaps

- **Thresholds are not tuned.** `0.95` is a conservative starting point, not a measured
  one. The right value depends on the embedding model and the traffic, so watch
  `switchboard_cache_semantic_similarity` before lowering it.
- **No cache-wide invalidation.** There is no admin endpoint to purge entries yet
  (Phase 6). For now, wait out the TTL, use `Cache-Control: no-cache` to refresh one
  entry, or delete `sb:cache:*` keys and `semantic_cache` rows directly.
- **Per-process fallback stores.** These are used only without Redis or Postgres. They
  are bounded, but they are not shared between replicas.
