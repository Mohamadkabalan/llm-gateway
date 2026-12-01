# 0015: Deploy on one VM with Docker Compose behind Caddy

- **Status:** accepted
- **Date:** 2026-11-30

## Context

PLAN.md §0 committed to Docker Compose plus a documented single-VM deploy, with Helm as
the next step. A deploy has to put HTTPS in front of three different audiences:

- applications calling the API;
- people using the admin UI;
- people using Grafana.

It also has to keep the metrics port, the admin API and the databases off the internet,
and spread requests across gateway replicas without anyone editing a config when the
replica count changes.

Two candidates for the edge:

- **nginx** needs certificates managed separately (certbot and a renewal hook), plus
  explicit `proxy_buffering off` for server-sent events.
- **Traefik** discovers containers through labels, which needs the Docker socket
  mounted into an internet-facing container.

## Decision

`deploy/compose.prod.yaml` and `deploy/Caddyfile`, documented in `docs/DEPLOY.md`.

- **Caddy is the only service with published ports.**
  - It gets certificates from Let's Encrypt itself and streams server-sent events
    without buffering.
  - It finds gateway replicas by DNS (`dynamic a`), so `SB_GATEWAY_REPLICAS` needs no
    other change.
  - The API name routes only `/v1/*`, `/health` and `/ready`.
  - The admin and Grafana names sit behind an IP allowlist, then their own sign-in.
- **Production differs from the local stack in a few ways:**
  - no fake provider and no demo key;
  - 10% trace sampling;
  - Redis capped, evicting only keys with a TTL;
  - Grafana reads the ledger as a read-only role;
  - container logs rotated.
- **The same images as development.** Nothing is published to a registry: the VM builds
  from the checkout, and `SB_VERSION` tags the result.

## Consequences

- One VM, one command, automatic HTTPS. The images, config and migrations are the ones
  CI tests.
- One VM is one failure domain. Postgres and Redis are on it unless they are pointed at
  managed services, which the gateway supports through its URLs alone.
- Building on the VM needs network access and a few minutes per upgrade. A registry and
  signed images would remove the build, at the cost of a release pipeline this project
  does not have yet.
- Caddy's `dynamic a` upstreams rely on passive health: a replica that refuses
  connections is retried elsewhere within `lb_try_duration`. A replica that accepts
  connections but is unhealthy is not detected until requests fail.
- Revisit when one VM is not enough:
  - a Helm chart (Deployments for the gateway, admin API and UI, a Job for
    migrations, a ConfigMap for `config/`);
  - managed Postgres with pgvector, and Redis or Valkey.
