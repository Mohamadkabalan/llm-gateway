# Switchboard

**A self-hostable LLM gateway.** Your applications call one OpenAI-compatible endpoint
with a virtual key. Switchboard:

- routes each request to the right provider and model;
- retries, and falls back to another model before the first token, so the client never
  sees the failure;
- answers repeated requests from a cache;
- enforces budgets and rate limits per team and key;
- records cost, tokens and latency for every call.

It speaks the Anthropic Messages API natively, translating thinking blocks and tools
both ways. Everything runs on your machine or VM, with no keys needed to try it.

```mermaid
flowchart LR
    apps["Your apps<br/>(OpenAI SDK, any language)"] -->|"Bearer sb_live_…"| gw

    subgraph gw["Switchboard gateway (stateless, 1..N replicas)"]
        direction LR
        p["auth → guardrails → routing → limits & budget<br/>→ cache → retries / fallback → stream"]
    end

    gw --> anthropic["Anthropic"] & openai["OpenAI"] & ollama["Ollama"]
    gw <--> redis[("Redis<br/>limits · breakers · cache")]
    gw <--> pg[("Postgres + pgvector<br/>keys · ledger · prompts")]
    gw -.->|"metrics, traces"| obs["Prometheus · Tempo · Grafana"]
    ui["Admin UI (Next.js)"] --> adminapi["Admin API"] --> pg
```

## Try it in 60 seconds

Requirements: Docker with Compose v2, [uv](https://docs.astral.sh/uv/) and make. No
provider keys: the stack includes a fake provider that speaks the OpenAI and Anthropic
APIs.

```bash
git clone <this repository> switchboard && cd switchboard
make up     # builds and starts everything, creates .env with a demo key ($5 budget)
export OPENAI_BASE_URL=http://127.0.0.1:7080/v1
export OPENAI_API_KEY="$(grep '^SWITCHBOARD_DEMO_KEY=' .env | cut -d= -f2-)"
```

**Python**, with the official SDK unchanged:

```python
from openai import OpenAI

client = OpenAI()  # reads OPENAI_BASE_URL and OPENAI_API_KEY
stream = client.chat.completions.create(
    model="fake-claude",  # an alias: the fake, through the real Anthropic translation
    messages=[{"role": "user", "content": "Hello"}],
    stream=True,
)
for chunk in stream:
    print(chunk.choices[0].delta.content or "", end="", flush=True)
```

**TypeScript**, the same:

```ts
import OpenAI from "openai";

const client = new OpenAI(); // reads OPENAI_BASE_URL and OPENAI_API_KEY
const stream = await client.chat.completions.create({
  model: "fake-claude",
  messages: [{ role: "user", content: "Hello" }],
  stream: true,
});
for await (const chunk of stream) process.stdout.write(chunk.choices[0]?.delta?.content ?? "");
```

Then look around:

- **Response headers.** Every response carries `x-switchboard-provider`,
  `x-switchboard-model`, `x-switchboard-attempts` and `x-request-id`.
- **Caching.** Use `model="fake-cached"`: the second identical request returns
  `x-switchboard-cache: HIT`.
- **Admin console.** At <http://127.0.0.1:7081>, sign in as `admin` with
  `SWITCHBOARD_ADMIN_PASSWORD` from `.env`. It covers teams, keys, budgets, usage with
  trace links, live routing and circuit breakers, prompts, and the audit log.
- **Grafana.** At <http://127.0.0.1:7300>, under *Dashboards → Switchboard*: overview,
  reliability, cost and gateway internals, with exemplars linking latency to traces.
- **Real models.** Put `ANTHROPIC_API_KEY` (or `OPENAI_API_KEY`) in `.env`, run
  `make up` again, and use `model="smart"` (Claude Sonnet 5.5, falling back to
  GPT-5.4 mini, then Claude Haiku 5.5).
- **Failover with no keys.** Follow [Try failover locally](docs/ROUTING.md#try-failover-locally).

The full walkthrough from a clean clone, with its transcript, is in
[docs/WALKTHROUGH.md](docs/WALKTHROUGH.md).

## Measured

<!-- bench:headline:start -->
| Measured | Result | Run |
|---|---|---|
| Streams completed per second by one gateway process, 200 streams ([how](docs/BENCHMARKS.md#gateway-added-latency)) | 31/s (direct to the provider: 78/s) | `overhead-20261130T232004Z-39b3e8f` † |
| Added time to first token, 200 streams, pass-through ([how](docs/BENCHMARKS.md#gateway-added-latency)) | p50 +3168 ms, p99 +4624 ms | `overhead-20261130T232004Z-39b3e8f` † |
| Added time to first token, 200 streams, Anthropic translation ([how](docs/BENCHMARKS.md#gateway-added-latency)) | p50 +3695 ms, p99 +5905 ms | `overhead-20261130T232004Z-39b3e8f` † |
| Streams that succeeded while the primary provider was killed ([how](docs/BENCHMARKS.md#fallback-under-failure-chaos)) | with fallback 99%, without fallback 0% | `chaos-20261130T224951Z-39b3e8f` † |
| Streams that succeeded while the primary provider was degraded ([how](docs/BENCHMARKS.md#fallback-under-failure-chaos)) | with fallback 100%, without fallback 1% | `chaos-20261130T224951Z-39b3e8f` † |
| Cost of 1,000 dolly-15k requests, everything on Sonnet 5.5 vs caches plus Haiku for short prompts ([how](docs/BENCHMARKS.md#cost-demo); simulated tokens, real prices) | $1.27 → $0.27 (-79%) | `costdemo-20261130T222840Z-39b3e8f` |

Runs marked † were made on a busy laptop, so their latencies are not decision-grade ([BENCHMARKS](docs/BENCHMARKS.md)). One process saturating at about 30 streams per second is the open decision in [ADR-0001](docs/adr/0001-python-over-go.md).
<!-- bench:headline:end -->

These numbers are generated from raw results in `bench/results/` by
`make benchmarks-doc`, never typed by hand. [docs/BENCHMARKS.md](docs/BENCHMARKS.md)
has the method, every table, the chaos charts and how to reproduce them.

## Features

| | |
|---|---|
| **API** | `/v1/chat/completions` (streaming and not, tools, vision, structured output), `/v1/embeddings`, `/v1/models`, `/v1/prompts/{name}`. Errors use the OpenAI shape, so SDKs raise their usual exceptions. |
| **Providers** | OpenAI; Anthropic through the native Messages API, with thinking blocks kept across tool loops; Ollama. Parameters a provider cannot take are dropped and listed in a header, or refused. ([PROVIDERS](docs/PROVIDERS.md)) |
| **Routing** | Aliases, first-match rules on model, team, key, tags, prompt size, tools or images, weighted and sticky A/B splits. Hot-reloaded YAML, validated with line numbers. ([ROUTING](docs/ROUTING.md)) |
| **Reliability** | Retries with backoff and a retry budget. Fallback is invisible to the client before the first token. Circuit breakers are shared by every replica through Redis. Hedged requests, first-token and idle timeouts. |
| **Caching** | An exact cache in Redis and an opt-in semantic cache in pgvector. Both are per team and honour `Cache-Control`, and the ledger records what each hit saved. ([CACHING](docs/CACHING.md)) |
| **Keys and money** | Hashed virtual keys; RPM, TPM and monthly budgets per key and team; soft-budget webhooks. Every request is priced from a versioned price table and written to a Postgres ledger. ([ACCOUNTING](docs/ACCOUNTING.md)) |
| **Observability** | OpenTelemetry traces with one span per upstream attempt. Prometheus metrics with trace exemplars. Four generated Grafana dashboards and ten alert rules. ([OBSERVABILITY](docs/OBSERVABILITY.md)) |
| **Admin console** | Next.js over a Python admin API: teams, keys (each secret shown once), budgets, usage, routing and breakers, prompts, audit log. Session auth and CSRF defences. ([ADMIN](docs/ADMIN.md)) |
| **Prompts** | Immutable versions with movable labels, rendered by the gateway (`prompt_ref`) or fetched. Cost and latency per version. ([PROMPTS](docs/PROMPTS.md)) |
| **Guardrails** | Plugins per alias, rule or everywhere. PII redaction on requests and on streamed answers; a blocklist. ([GUARDRAILS](docs/GUARDRAILS.md)) |
| **Deploy** | Docker Compose. One VM behind Caddy with automatic HTTPS. ([DEPLOY](docs/DEPLOY.md)) |

## How it compares

Researched on 2026-11-30 from each project's own docs and repository (linked). "Paid"
means an enterprise or paid tier; "—" means the docs we read do not describe it.
Corrections are welcome.

| | Self-hosted, license | Semantic cache | Virtual keys and budgets | PII redaction | Prompt registry |
|---|---|---|---|---|---|
| **Switchboard** | Yes, Apache-2.0 | Yes (pgvector, opt-in) | Yes, per key and team | Yes, including streamed answers | Yes, versions and labels |
| [LiteLLM](https://docs.litellm.ai/docs/proxy/caching) | Yes, MIT plus a proprietary `enterprise/` | Yes (Redis, Valkey, Qdrant) | Yes (per-model budgets paid) | Yes (Presidio) | Config files, or external tools |
| [Portkey](https://github.com/Portkey-AI/gateway) | Yes, MIT gateway; hosted app | Paid (enterprise) | Keys yes; [budgets paid](https://portkey.ai/docs/product/ai-gateway/virtual-keys/budget-limits) | Paid | Yes (hosted) |
| [Helicone](https://github.com/Helicone/helicone) | Yes, Apache-2.0; hosted | — (exact only) | Rate limits by header | — | Yes |
| [Bifrost](https://github.com/maximhq/bifrost) | Yes, Apache-2.0; paid extras | Yes | Yes | [Paid](https://www.getmaxim.ai/enterprise) | Yes (deployments paid) |
| [Agent Router](https://github.com/envoyproxy/ai-gateway) (was Envoy AI Gateway) | Yes, Apache-2.0, Kubernetes | — | Token quotas and rate limits | — | — |
| [Kong AI Gateway](https://developer.konghq.com/ai-gateway/) | Yes, Apache-2.0 core; most AI plugins paid | [Paid](https://developer.konghq.com/plugins/ai-semantic-cache/) (Redis, pgvector) | Consumers; token and cost limits paid | Paid | Templates |
| [Cloudflare AI Gateway](https://developers.cloudflare.com/ai-gateway/) | No, managed (core free) | [Not yet](https://developers.cloudflare.com/ai-gateway/features/caching/index.md) | Spend limits | DLP | — |
| [OpenRouter](https://openrouter.ai/docs/quickstart) | No, managed | — (exact only) | Per-key credits and budgets | Redact or block policies | Presets |

**What each does better than Switchboard:**

- **[LiteLLM](https://github.com/BerriAI/litellm).** Breadth: 100+ providers and
  endpoints Switchboard lacks (images, audio, batches, rerank, Responses). It also has
  a large ecosystem of integrations. Its published overhead is
  [8 ms p95 at 1,170 RPS on four instances](https://docs.litellm.ai/docs/benchmarks).
- **[Portkey](https://github.com/Portkey-AI/gateway).** A managed service with a full
  prompt and observability studio, and edge deployment on Cloudflare Workers. It is
  now part of
  [Palo Alto Networks](https://www.paloaltonetworks.com/company/press/2026/palo-alto-networks-completes-acquisition-of-portkey-to-secure-ai-agents).
- **[Helicone](https://github.com/Helicone/helicone).** Much deeper LLM observability:
  sessions, user analytics, datasets and a playground. It has been in maintenance mode
  since [Mintlify acquired it](https://www.mintlify.com/blog/mintlify-acquires-helicone)
  in March 2026.
- **[Bifrost](https://docs.getbifrost.ai/benchmarking/getting-started).** Go: it claims
  microseconds of overhead at 5,000 RPS against a mocked backend. It also offers an MCP
  gateway, Helm and Terraform deployment, and a cluster mode.
- **[Agent Router](https://theagentrouter.ai/docs/capabilities/).** Kubernetes-native
  on Envoy's C++ data plane, with Gateway API routing to self-hosted model servers and
  foundation governance.
- **[Kong](https://developer.konghq.com/plugins/ai-proxy-advanced/).** A mature API
  management platform: richer load balancing (semantic, lowest-latency,
  consistent-hash), many guardrail integrations, and a hosted control plane with
  enterprise support.
- **[Cloudflare](https://developers.cloudflare.com/ai-gateway/reference/pricing/index.md).**
  Zero operations on a global edge, a free core tier, unified billing, and Cloudflare's
  Zero Trust and DLP.
- **[OpenRouter](https://openrouter.ai/docs/features/provider-routing).** Hundreds of
  models, including image, video and audio, on one bill. Its routing is driven by
  provider health it sees across all its customers, which a single-tenant gateway
  cannot see.

**Where Switchboard fits:** self-hosted with nothing paywalled. The semantic cache,
budgets, guardrails with streaming redaction, the prompt registry and the admin console
are all in the Apache-2.0 code. It translates the Anthropic API natively, and every
claim is backed by tests and published measurements you can rerun.

## Limitations

- **Three providers.** OpenAI, Anthropic and Ollama. Others need an adapter
  (`src/switchboard/providers/`). Chat and embeddings only: no images, audio, batches or
  the Responses API.
- **One process is one core, and it saturates early.** On the development laptop, one
  gateway process topped out at about 30 streams per second (3,000 chunks/s), with p99
  added time to first token in seconds beyond that. A profile puts the cost in the
  per-chunk I/O path rather than in any one function. Replicas are stateless, so
  capacity scales with processes. Whether to optimize the hot path or rewrite the data
  plane is the open [ADR-0001](docs/adr/0001-python-over-go.md) decision; it waits on
  `make bench` on a quiet machine, since the published runs come from a busy laptop.
- **The cost demo is simulated by default.** Real prices and a real ledger, but the
  fake provider's tokens, and no measure of answer quality.
  `make cost-demo-live` runs it against real providers after a priced pilot.
- **No SSO, no RBAC.** Admin users are equal; there is no self-service password reset.
- **Guardrails are regexes.** The PII redactor is not data-loss prevention; its misses
  are documented as tests.
- **One VM is the documented deploy.** A Helm chart is the next step
  ([DEPLOY](docs/DEPLOY.md#beyond-one-vm)).

## Documentation

- **Using it:**
  - [ROUTING](docs/ROUTING.md): routing and reliability;
  - [CACHING](docs/CACHING.md): the caches;
  - [ACCOUNTING](docs/ACCOUNTING.md): keys, limits, budgets, pricing;
  - [PROMPTS](docs/PROMPTS.md): the prompt registry;
  - [GUARDRAILS](docs/GUARDRAILS.md): guardrails;
  - [PROVIDERS](docs/PROVIDERS.md): what is translated, dropped or refused.
- **Running it:**
  - [DEPLOY](docs/DEPLOY.md): one VM behind Caddy;
  - [ADMIN](docs/ADMIN.md): the admin console;
  - [OBSERVABILITY](docs/OBSERVABILITY.md): traces, dashboards, alerts.
- **Measuring it:**
  - [BENCHMARKS](docs/BENCHMARKS.md): latency, capacity, chaos, cost;
  - [WALKTHROUGH](docs/WALKTHROUGH.md): the definition of done from a clean clone.
- **Why it is built this way:**
  - [docs/adr](docs/adr): 16 decision records;
  - [PLAN.md](PLAN.md): the plan, the phases and their notes.

## Development

```bash
make install            # dependencies and git hooks
make lint test          # ruff, mypy --strict, actionlint; unit and component tests
make up                 # the full stack
make test-integration   # the OpenAI Python SDK against the running stack
make test-sdk-ts        # the OpenAI TypeScript SDK: a tool round trip via the Anthropic path
make test-ui            # admin UI: generated types, ESLint, tsc, Vitest (needs pnpm)
make test-e2e           # admin UI end to end with Playwright (in Docker)
make bench-smoke        # 30 s of load through the stack; fails on any error (CI runs it)
make test-live          # real Claude and OpenAI through the gateway (keys in .env)
make help               # everything else: bench, chaos, cost-demo, dashboards, keys, ...
```

Ports bind to `127.0.0.1` and can be changed in `.env` (created from `.env.example`).

## License

[Apache-2.0](LICENSE)
