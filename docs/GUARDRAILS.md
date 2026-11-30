# Guardrails

Guardrails sit between clients and providers. They can rewrite or refuse a request
before it is sent, and filter or stop an answer as it streams back. Switchboard ships
two:

- **`PIIRedactor`** replaces email addresses and phone numbers with `[EMAIL]` and
  `[PHONE]`.
- **`Blocklist`** refuses requests, or stops answers, that contain configured terms.

Your own are a small Python class away.

## Configuration

```yaml
guardrails:                      # top level of routing.yaml: name → plugin
  pii_redaction:
    plugin: switchboard.guardrails.pii:PIIRedactor
    config: { entities: [email, phone], apply_to: [request, response] }
  no-codenames:
    plugin: switchboard.guardrails.blocklist:Blocklist
    config: { terms: ["project nightingale"] }

defaults:
  guardrails: [pii_redaction]    # every chat request

aliases:
  partner-bot:
    targets: [{ model: anthropic/claude-haiku-5-5 }]
    guardrails: [no-codenames]   # this alias, on top of the defaults

rules:
  - name: regulated-teams
    when: { tags_any: [regulated] }
    use: { alias: smart, guardrails: [no-codenames] }   # added to smart's own
```

- **The lists combine.** A request gets the defaults, then its route's guardrails, then
  its rule's, each once and in that order. They are additive by design: an alias or
  rule cannot turn off a guardrail that `defaults` applies everywhere.
- **Chat only.** Guardrails apply to chat completions. Embedding routes cannot have
  them, and the config check says so.
- **Built at load time.** Plugins are imported and constructed when the config loads.
  An unknown plugin, an unknown guardrail name or an invalid option is a config error
  with its YAML line. At startup that stops the gateway; on a hot reload the previous
  config stays in service.

The shipped config defines `pii_redaction` and the alias `fake-private`, which uses it
with the fake provider and needs no keys.

## Where guardrails run

```text
request ─► prompt_ref rendered ─► route ─► request guardrails ─► admission ─► cache ─► provider
                                              │ rewrite or block                         │
client ◄─────────────── response guardrails (every text delta, holdback) ◄────────────────┘
```

**Requests** are checked after routing (the route decides which guardrails apply) and
before admission, the cache key and the upstream call. A redacted value therefore never
reaches a cache key, a cached answer or a provider.

- A rewrite (redaction) replaces the request for everything after it.
- A **block** is a `400` with `code: "guardrail_blocked"` and a message naming the
  guardrail. The provider is never called, and the ledger row's status is
  `guardrail_blocked`.

**Answers** pass through every response filter, delta by delta, in both streaming and
non-streaming modes:

- What the client receives and what the cache stores is the filtered answer.
- Cached answers are filtered again when they are replayed, in case the guardrails
  changed after the answer was cached.
- A filter may **hold back** text, up to 64 characters for the PII redactor, so it can
  see a match that spans chunks before releasing it.
- A **block** ends the answer early with `finish_reason: "content_filter"` (the OpenAI
  convention for filtered output), and the gateway stops reading from the provider.
  Text already streamed stays streamed; the blocked term itself is never sent.

## The PII redactor

| Option | Default | |
|---|---|---|
| `entities` | `[email, phone]` | Which to redact. |
| `apply_to` | `[request, response]` | Where. |
| `holdback` | `64` | Characters held back in streams (16-4096). Matches up to this length are caught across any chunk split. |

**What it covers.**

- Requests: the text of every message (string content and text parts), whatever the
  role.
- Answers: the answer text.
- Not covered: tool-call arguments, tool definitions and refusals.

**Streaming gives the same result as the whole text.** For every match shorter than the
holdback, streamed redaction is identical to redacting the complete text, whatever the
chunk boundaries. A Hypothesis property test checks this with random splits, and the
component tests check it with an address split across three chunks.

**It is regex matching, not data-loss prevention.** Its corpus
(`tests/unit/test_guardrails.py`) records its limits as tests:

- **Caught:** ordinary addresses, including subdomains, `+tags` and long TLDs. Phone
  numbers written with separators (`(415) 555-2671`, `415.555.2671`,
  `+44 20 7946 0958`, `020 7946 0958`) and E.164 (`+14155552671`).
- **Left alone:** dates, times, prices, IP addresses, version numbers, unseparated
  digit runs such as order numbers, and `user@localhost`.
- **Missed:** unseparated 10-digit numbers (`4155552671`), obfuscated addresses
  (`ada [at] example.com`), 7-digit local numbers (`555-2671`) and numbers written in
  pairs (`+33 1 23 45 67 89`).
- **False positives:** grouped digits that look like a phone number (`12 345 678`,
  `1234-567-890`).

If a miss would matter, put a dedicated DLP service behind the guardrail interface.

## The blocklist

`terms` (required): whole-word, case-insensitive matches. `apply_to` defaults to
`[request, response]`.

## Writing a guardrail

```python
from switchboard.guardrails.base import Block, RequestContext, ResponseFilter
from switchboard.schemas.chat import ChatRequest


class NoShouting:
    def __init__(self, name: str, config: dict) -> None:  # config from routing.yaml
        self.name = name

    async def check_request(self, request: ChatRequest, ctx: RequestContext) -> ChatRequest | Block:
        # Return the request, a modified copy (request.model_copy(update=...)), or a Block.
        return request

    def response_filter(self, ctx: RequestContext) -> ResponseFilter | None:
        return _Lower()  # a new filter per request, or None for request-only guardrails


class _Lower:
    def feed(self, text: str) -> str | Block:  # each delta; return what may be sent now
        return text.lower()

    def flush(self) -> str | Block:  # the end: return anything held back
        return ""
```

Then reference it as `plugin: mypackage.guardrails:NoShouting`. The module must be
importable by the gateway, so install it in the image.

- **`RequestContext`** carries the request id, team, key name and route, so a guardrail
  can apply per-team policies.
- **`check_request` is async** and may call another service. Keep it fast: it is on
  every request's path.
- **`feed` and `flush` run per chunk** and must not block.
- To match across chunks, use `switchboard.guardrails.patterns.StreamMatcher`, the
  holdback engine both bundled guardrails use.

## Metrics

`switchboard_guardrail_actions_total{guardrail, stage, action}`, where `stage` is
`request` or `response` and `action` is `rewritten`, `redacted` (one per match) or
`blocked`. It is on the gateway internals dashboard. Blocked requests are also in the
ledger, with status `guardrail_blocked`.

## Not done

**Payload logging after redaction** (PLAN.md §10, `log_payloads`) is not built. The
gateway still never logs prompt or answer content.
