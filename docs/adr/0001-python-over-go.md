# 0001: Python (not Go) for the gateway, with a measured decision gate

- **Status:** accepted
- **Date:** 2026-11-27

## Context

Switchboard sits on the request path of every LLM call, so its own overhead matters.
Reviewers will read the code and the benchmark numbers.

Go is the conventional choice for proxies. Its per-chunk CPU cost and per-connection
memory are lower, goroutines make hundreds of concurrent streams trivial, and a static
binary is simple to ship. Several newer gateways are written in Go or Rust for these
reasons, and a Go implementation would very likely post better absolute overhead numbers.

The workload, though, is I/O-bound. Upstream time to first token is hundreds of
milliseconds to seconds, and the gateway's job is to add single-digit milliseconds. Most
of the code is JSON reshaping between provider formats, accounting and policy, where
iteration speed and testability matter more than raw speed. Python also has the
ecosystem: provider wire formats are documented with Python examples, and OpenTelemetry
GenAI conventions, tokenizers and pgvector clients all exist. AI-infrastructure readers
read it fluently. All shared state lives in Redis and Postgres, so the gateway scales
horizontally by adding replicas.

## Decision

Write the gateway in Python 3.14 with FastAPI, httpx, Pydantic v2, uvloop and orjson.
Keep the hot path disciplined:

- no Pydantic validation per stream chunk
- orjson for serialization
- pooled upstream connections
- one Redis round trip for admission
- plain ASGI middleware (no `BaseHTTPMiddleware`)

## Consequences

- **Decision gate (Phase 1):** before any features exist, measure added time to first
  token for one gateway process against the fake provider. The target is p99 ≤ 25 ms at
  200 concurrent streams on the bench machine. That target is my choice, not a
  measurement. If we miss it badly, we stop and choose between optimizing the hot path
  and switching languages, while the codebase is still small.
- One process uses about one core, so throughput comes from replicas. The benchmark
  reports single-process numbers and states this plainly.
- The upstream HTTP transport is isolated (`providers/http.py`), so if measurements
  show httpx's connection pool to be the bottleneck it can be swapped without touching
  the adapters.

## Gate measurement (Phase 8, 2026-11-30): missed, decision pending

The gate was never measured in Phase 1: that run was invalidated by a busy machine. The
first published runs, in Phase 8, were made on the same busy laptop (load average 4–6,
other projects' containers running), so they are flagged noisy. The finding below is
large enough that noise does not explain it.

- **The result** (`bench/results/overhead-20261130T232004Z-39b3e8f`). One gateway
  process, pinned to one physical core (two SMT threads), levels off at about 30
  completed streams per second whatever the concurrency:
  - 18.7/s at 50 streams, 31/s at 200 and 29/s at 500;
  - the direct baseline reaches 19.7/s, 78/s and 169/s.

  The fake streams 100 chunks per stream, so the gateway handles about 3,000 chunks/s
  at one core's worth of CPU (`docker stats` mean 106%). At 200 streams, p99 added TTFT
  is **+4.6 s** against the 25 ms target: requests queue behind a saturated event
  loop. At 50 streams, below saturation, p50 added TTFT is +29 ms on the pass-through
  path.
- **Where the CPU goes** (`bench/results/profile-20261130T235059Z-39b3e8f`, py-spy at
  200 streams; own time by package):

  | Package | Share | What it is |
  |---|---:|---|
  | uvicorn | 29% | Nearly all of it one line: the socket write for each chunk sent to the client |
  | Switchboard | 24% | Spread across the per-chunk path; no single frame above 2% |
  | asyncio and the native event loop | 23% | |
  | aiohttp | 12% | Reading the upstream stream |
  | Redis, Starlette, tracing, logging | 10% | |

  The cost is the per-chunk I/O path, with one read and one write syscall per chunk,
  each through several Python layers. It is not one slow function in Switchboard's
  code. The fake provider does half as much I/O per chunk and manages a similar rate
  per core (78/s on two worker processes). That suggests syscalls are expensive on this
  WSL2 and Docker Desktop host as well.
- **Options, for you to choose from:**
  1. **Measure on a quiet, dedicated-CPU VM first** (`make bench`). The per-core
     ceiling there may be several times higher. This is cheap and should come before
     any rewrite.
  2. **Use more cores.** One process uses one core by design (above). Several uvicorn
     workers or replicas per host scale throughput with cores, and the shared state is
     already in Redis and Postgres.
  3. **Optimize the hot path.**
     - Coalesce chunks that arrive in one upstream read into one client write.
     - Pass OpenAI-format chunks through without re-encoding when nothing (guardrails,
       usage capture) needs them.
     - Write SSE frames to the transport below the ASGI layers.

     These cut the per-chunk syscalls and layers directly.
  4. **Rewrite the data plane in Go.** It would pay the same syscalls per chunk but
     with less work around them, on every core. This is the costliest option.

  My recommendation is 1, then 3 for the first two items. A rewrite is warranted only
  if the per-core rate on a quiet VM is still far from the target.
