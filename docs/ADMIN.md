# Admin console

The admin console manages teams, keys and budgets, reports usage from the ledger, and
shows the live routing config, replicas and circuit breakers. It has two processes:

```text
browser ──► admin UI (Next.js, :3000 → 127.0.0.1:7081)
                │  server components: GET with the session cookie
                │  /admin/api/* route handler: same-origin proxy for the browser
                ▼
           admin API (FastAPI, :8081, internal network; 127.0.0.1:7082 locally)
                │
                ├── Postgres: teams, keys, the usage ledger, admin users, audit log
                └── Redis: sessions, key invalidation, replica reports, breakers, cache
```

The **UI is a thin client**. Every rule (authentication, authorization, validation,
auditing) lives in the Python admin API, the only process that changes data
(ADR-0008).

- **Pages.** Server components read with the user's session cookie.
- **Browser calls.** The browser calls `/admin/api/*` on the UI's own origin, and a
  route handler forwards those calls on the internal network. The browser never talks
  to the admin API directly, so there is no CORS and the cookie never leaves the UI's
  origin.
- **Typed contract.** The UI's TypeScript types are generated from the admin API's
  OpenAPI schema.

## Signing in

`make up` creates the user `admin` with the password `SWITCHBOARD_ADMIN_PASSWORD`
from `.env`, which `make secrets` generates. To add more users:

```bash
docker compose -f deploy/compose.yaml --env-file .env exec admin switchboard create-admin --username ada
```

There is no sign-up and no password reset over the web, and the CLI has no reset command
yet. To replace an account, create a new one with `create-admin`, then disable the old
one in Postgres:

```sql
UPDATE admin_users SET disabled = true WHERE username = '…';
```

A disabled user cannot sign in again. Sessions they already hold run until their idle or
hard limit.

## Security

- **Passwords.** Hashed with argon2id (64 MiB, 3 passes) and verified in a worker
  thread. An unknown username is checked against a dummy hash, so timing does not
  reveal which users exist.
- **Sessions.**
  - The session id is random (256-bit) and opaque, sent in an
    `HttpOnly; Secure; SameSite=Strict` cookie. Browsers accept `Secure` cookies from
    `http://localhost` and `http://127.0.0.1`, so this works locally too.
  - Redis stores the session under the SHA-256 of the id, never the id itself.
  - A session ends after 30 minutes idle or 12 hours in total
    (`SWITCHBOARD_ADMIN_SESSION_IDLE_SECONDS`, `…_MAX_SECONDS`).
  - Signing out ends it at once.
- **Changes need three proofs** on top of the `SameSite=Strict` cookie:
  - an `Origin` in `SWITCHBOARD_ADMIN_ORIGINS`;
  - `Content-Type: application/json`;
  - `X-Switchboard-CSRF: 1`.

  A cross-site form or a `fetch` without CORS cannot produce all three. A unit test
  checks every route in the OpenAPI schema for the CSRF defences and for a 401 without
  a session.
- **Login throttling.** After 10 failures for a username, or 50 from one address,
  within 15 minutes, sign-ins get 429 until the window passes.
- **Audit log.** The `audit_log` table records every change: actor, action, target,
  details and address. Sign-ins and failures are recorded too. The table is
  append-only, and key secrets never appear in it.
- **Security headers.** The UI sends a CSP with no third-party origins, plus
  `frame-ancestors 'none'`, `X-Frame-Options: DENY` and `Referrer-Policy: no-referrer`.
  The admin API sends `Cache-Control: no-store` on every response.
- **Where authentication is enforced.** The UI's Proxy (`src/proxy.ts`) only redirects
  visitors without a session cookie to `/login`. Authentication is enforced by the
  admin API on every call.

## What it does

| Page | Admin API |
|---|---|
| **Overview:** this month's spend, cache savings, requests, error and cache hit rates, spend by team against budget | `GET /admin/api/overview` |
| **Teams:** create; edit hard and soft budgets, RPM/TPM and allowed models; utilization bars | `GET/POST /teams`, `PATCH /teams/{id}` |
| **Keys:** list and filter; create (the secret is shown once); edit limits and tags; revoke; last used and spend | `GET/POST /keys`, `PATCH /keys/{id}`, `POST /keys/{id}/revoke` |
| **Usage:** daily spend by team or model, latency and TTFT percentiles by model, recent requests with filters, each linked to its trace | `GET /usage/daily`, `/usage/latency`, `/usage/requests` |
| **Routing:** the routing file and its validation, aliases and rules, every replica's config version and last reload with errors, live circuit breakers, Reload | `GET /routing`, `GET /routing/breakers`, `POST /routing/reload` |
| **Prompts:** versions, labels (move to roll forward or back), a diff between any two versions, spend and latency per version, an editor for the next version | `GET /prompts`, `GET /prompts/{name}`, `POST /prompts/{name}/versions`, `PUT`/`DELETE /prompts/{name}/labels/{label}` ([PROMPTS.md](PROMPTS.md)) |
| **Audit log** | `GET /audit` |
| (API only) **Purge the cache:** one team's entries or all, by tier | `POST /cache/purge` |

How changes reach the gateways:

- **Limits.** Limit changes and revocations are published on `sb:chan:invalidate`, so
  every gateway replica drops the cached key or team at once. An integration test
  checks that a revoked key is refused within a second.
- **Config reload.** **Reload** publishes on `sb:chan:config`. Each replica reloads
  `routing.yaml` from its file and reports the result under `sb:replica:<id>`. Replicas
  report every 15 s anyway, so the Routing page shows which config each one runs and
  any errors from its last reload. The routing config itself stays read-only and lives
  in git.

## Development

```bash
make up                 # the whole stack, including admin and admin-ui
make admin-types        # after changing the admin API: openapi.json + TypeScript types
make test-ui            # types fresh, ESLint, tsc --noEmit, Vitest (needs pnpm)
make test-e2e           # Playwright in Docker against the running stack
cd web/admin && ADMIN_API_URL=http://127.0.0.1:7082 pnpm dev   # UI with hot reload on :3000
```

To run the UI with `pnpm dev`, add `http://localhost:3000` to `SWITCHBOARD_ADMIN_ORIGINS`
in `.env` and restart the `admin` service.

The UI is Next.js (App Router), TypeScript strict, Tailwind, small shadcn-style
components, Recharts and TanStack Query. pnpm resolves only package versions at least
14 days old (`pnpm-workspace.yaml`), the same cooldown `uv` applies to Python packages.

CI runs the UI job (types, ESLint, tsc, Vitest, build) in a pinned Node image, and
Playwright in its own image against the compose stack. The end-to-end test signs in,
creates a key, checks that its secret is shown once and works on the gateway, revokes
it, and checks that the gateway refuses it.

## Settings

| Setting | Default | |
|---|---|---|
| `SWITCHBOARD_ADMIN_PORT` | `8081` | The admin API's port. |
| `SWITCHBOARD_ADMIN_ORIGINS` | `["http://127.0.0.1:7081","http://localhost:7081"]` | Origins allowed to make changes: the UI's URL. A JSON list. |
| `SWITCHBOARD_ADMIN_COOKIE_SECURE` | `true` | |
| `SWITCHBOARD_ADMIN_SESSION_IDLE_SECONDS` / `…_MAX_SECONDS` | `1800` / `43200` | |
| `SWITCHBOARD_ADMIN_TRUST_FORWARDED_FOR` | `true` | Take the client address from the UI proxy's `X-Forwarded-For`. |
| `SWITCHBOARD_GRAFANA_URL` | unset | Where the UI links traces. |
| `ADMIN_API_URL` (UI) | `http://127.0.0.1:7082` | The admin API, from the UI's server. |
