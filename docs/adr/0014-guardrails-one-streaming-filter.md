# 0014: Guardrails filter answers through one streaming interface

- **Status:** accepted
- **Date:** 2026-11-30

## Context

PLAN.md §12 sketched a guardrail with three hooks: `before_request`,
`after_response(ChatResult)` for complete answers, and `stream_filter` for streamed
ones. ADR-0003 means every upstream call streams anyway. A non-streaming client gets an
answer the gateway assembled from stream events.

With two answer hooks, every guardrail would implement its logic twice, once over
complete text and once over chunks with a holdback window. The two could disagree. A
redactor whose streamed path missed a match its whole-text path caught would leak data
to exactly the clients that stream, and a test suite would have to prove the
equivalence for every plugin.

## Decision

A guardrail has two methods (`switchboard/guardrails/base.py`):

- **`check_request(request, ctx)`**, async. It returns the request, a rewritten
  request, or a `Block`. It runs after routing, because the route decides which
  guardrails apply, and before the cache key and the upstream call.
- **`response_filter(ctx)`**, which returns a new per-request `ResponseFilter`, or
  `None` for a request-only guardrail. The filter has two synchronous methods:
  - `feed(text)` returns what may be sent now;
  - `flush()` returns what was held back, at the end of the answer.

  Either may return a `Block` instead.

`ResponseGuard` chains the filters over the normalized stream events. Streaming and
non-streaming answers pass through the same chain, because the non-streaming body is
assembled from filtered events.

- A block in the answer ends it with `finish_reason: "content_filter"`, and the gateway
  stops reading upstream.
- A block in the request is a 400 `guardrail_blocked`.
- `StreamMatcher` is the shared holdback engine. It holds back the last `hold`
  characters, and moves the cut to the start of any match that crosses it.

Guardrail lists combine: defaults, then alias, then rule, deduplicated. An alias or a
rule can add a guardrail but never remove one that defaults apply.

## Consequences

- A plugin is written once, and streams cannot behave differently from complete
  answers.
- The equivalence is tested once, on the engine: a Hypothesis property checks that
  streamed redaction equals whole-text redaction under random chunk splits.
- `feed` and `flush` are synchronous and run per chunk, so a filter cannot call a
  service mid-stream. A guardrail that needs a remote classifier on the answer would
  need an async variant. Request checks can already be async.
- Holdback delays text by up to `hold` characters (64 for the PII redactor). On a
  guarded route the client's first text arrives once more than 64 characters have
  come from upstream, about 16 tokens later than it otherwise would. The last 64
  characters arrive with the end of the answer.
- Revisit if a real use needs whole-answer context, such as a classifier scoring the
  complete response. That would add an optional async `on_complete` hook, called with
  the assembled text before the final event is released.
