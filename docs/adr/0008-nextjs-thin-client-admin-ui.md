# 0008: A Next.js admin UI as a thin client over a Python admin API

- **Status:** accepted
- **Date:** 2026-11-30

## Context

The admin console has to manage teams, keys, budgets and usage, and show the live routing
state. You chose Next.js and TypeScript for the UI (PLAN.md §20). The business rules
already exist in Python: key hashing and creation, limits, revocation over Redis pub/sub,
the ledger schema and the routing config. Implementing them a second time in TypeScript
would let the two drift apart, and every security rule would need two implementations.

## Decision

- **All logic in Python.** The admin API (`switchboard serve-admin`, FastAPI) holds all
  logic and all authorization. It is a separate process on the internal network only,
  in the gateway's image.
- **The UI renders.** The Next.js app holds no data and no rules:
  - Server components read through the admin API with the user's session cookie.
  - Browser mutations go to `/admin/api/*` on the UI's own origin, and a route handler
    forwards them. The path is the admin API's own, so one generated, typed client
    (`openapi-fetch`) works in both places. The plan had `/api/*`; the identical path
    is simpler and changes nothing else.
  - The UI's Proxy (`proxy.ts`, formerly middleware) only redirects to `/login`.
- **Same origin.** The session cookie is `SameSite=Strict` on the UI's origin. The
  admin API is never exposed to browsers, so there is no CORS to configure.
- **Generated types.**
  - The admin API's OpenAPI schema is committed as `web/admin/openapi.json`, and the
    TypeScript types are generated from it with `openapi-typescript`.
  - A Python test fails if the committed schema is stale, and the UI job fails if the
    generated types are.
  - Operation ids are camelCase function names (`listTeams`), so the generated
    TypeScript reads naturally.

## Consequences

- **One source of truth.** Every rule lives in one place. A change to the admin API
  that the UI does not handle fails type-checking, not production.
- **Two more services.** The admin API and the UI each have their own image, health
  check and CI job. The UI adds a Node toolchain (pnpm, with a 14-day supply-chain
  cooldown, like `uv`).
- **Security tests against the API.** They cover every route of the API, independently
  of the UI. The UI's end-to-end test covers the flow a user sees.
- **Revisit if** the UI needs server-side logic of its own, such as a dashboard query
  the admin API cannot express. The answer then is a new admin API endpoint, not logic
  in Next.js.
