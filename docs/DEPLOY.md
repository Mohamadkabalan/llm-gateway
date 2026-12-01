# Deploying on one VM

`deploy/compose.prod.yaml` runs Switchboard on a single Linux VM behind Caddy, with
HTTPS certificates from Let's Encrypt. It suits a team or a company's internal traffic.
For more than one machine, see [Beyond one VM](#beyond-one-vm).

```text
             :443 (HTTPS, HTTP/3)
internet ──► Caddy ─┬─ api.example.com     ──► gateway ×2  (/v1/*, /health, /ready only)
                    ├─ admin.example.com   ──► admin UI ──► admin API
                    └─ grafana.example.com ──► Grafana
                       (admin and Grafana: optional IP allowlist, then their own sign-in)

internal network:   Postgres (pgvector) · Redis · Prometheus · Tempo
```

Only Caddy publishes ports. The gateway's metrics port, the admin API, the databases
and the observability stack are reachable only on the internal Docker network. Unlike
the local stack, there is no fake provider and no demo key.

## What you need

- **A VM.** Linux with Docker Engine and the Compose plugin (v2). For a start, 2 vCPUs
  and 4 GB of RAM; each gateway replica uses about one core at full load.
- **Three DNS names** pointing at the VM, for the API, the admin UI and Grafana.
- **Open ports.** 80 and 443 (TCP) open to the internet, plus 443/UDP for HTTP/3.
  Let's Encrypt validates over port 80, and Caddy redirects it to HTTPS.
- **Provider keys** for the providers in `config/routing.yaml`.

## Install

```bash
git clone <your fork> switchboard && cd switchboard
cp deploy/prod.env.example deploy/.env.prod && chmod 600 deploy/.env.prod
$EDITOR deploy/.env.prod
```

Fill in every empty value in `deploy/.env.prod` (the file explains each):

- **Names.** The three domains, and `SB_ACME_EMAIL`, the contact for your
  Let's Encrypt account.
- **Secrets.** Generate each one with
  `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
- **The key pepper is special.** `SWITCHBOARD_KEY_PEPPER` keys every stored API-key
  hash. Changing it invalidates every key, and losing it makes them unrecoverable, so
  keep a copy in your secrets manager.
- **Provider keys.** Your `ANTHROPIC_API_KEY` and `OPENAI_API_KEY`.

Review `config/routing.yaml`: the shipped file includes the `fake-*` aliases, which point
at a fake provider that production does not run. Remove them, or leave them and accept
that requests to them fail. Then start:

```bash
docker compose -f deploy/compose.prod.yaml --env-file deploy/.env.prod up -d --build --wait
```

The first start builds the images, runs the database migrations, creates the admin user
`admin`, and obtains the certificates. Then check it:

```bash
curl -fsS https://api.example.com/ready                     # {"status":"ready",...}
docker compose -f deploy/compose.prod.yaml --env-file deploy/.env.prod ps
```

Sign in at `https://admin.example.com` as `admin` with `SWITCHBOARD_ADMIN_PASSWORD`, then
create teams and keys there (or with the CLI below). Applications use
`https://api.example.com/v1` as their OpenAI base URL.

To avoid typing the long command, define an alias:

```bash
alias sb='docker compose -f deploy/compose.prod.yaml --env-file deploy/.env.prod'
sb exec gateway switchboard create-team research --budget 500 --soft-budget 400
sb exec gateway switchboard create-key --team research --name app --rpm 600
```

## What the configuration does

- **Gateway replicas.** Two by default (`SB_GATEWAY_REPLICAS`). Caddy finds every
  replica by DNS (`dynamic a`, refreshed every 10 s) and balances by least connections.
  A request to a replica that is restarting is retried on another, which is safe
  because nothing was sent. Prometheus also discovers replicas by DNS. All shared state
  is in Redis and Postgres, so replicas are interchangeable.
- **Streaming.** Caddy flushes server-sent events as they arrive. A gateway being
  stopped has 25 s to finish its streams (`stop_grace_period` is 30 s).
- **What the API name serves.** `/v1/*`, `/health` and `/ready`, and nothing else.
  `/metrics` is on another port and is never routed.
- **Admin UI and Grafana.** Both sit behind `SB_ADMIN_ALLOW`, a list of CIDRs; anyone
  else gets a 403. It defaults to everyone, so narrow it to your office or VPN. Each
  then has its own sign-in. The admin API accepts changes only from the admin UI's
  origin (`https://<SB_ADMIN_DOMAIN>`), so CSRF protection works as described in
  [ADMIN.md](ADMIN.md#security).
- **Grafana's database access.** Grafana reads the ledger as `grafana_reader`, a
  read-only role that can see `usage_events` and team names and nothing else
  (`deploy/postgres/grafana-reader.sql`, applied on every start).
- **Tracing.** 10% of requests are sampled (`SWITCHBOARD_TRACE_SAMPLE_RATIO`).
- **Redis.** Capped at `SB_REDIS_MAXMEMORY` (512 MB). When full, it evicts only keys
  with a TTL, which are cache entries; counters and sessions without a TTL are never
  evicted. It writes an append-only file, so rate-limit and budget counters survive a
  restart. The ledger in Postgres is the source of truth for spend in any case.
- **Logs.** JSON, rotated at 5 × 20 MB per container.
- **Containers.** Read-only root filesystems, no Linux capabilities, and
  `no-new-privileges`.

## Operating it

**Config changes.** `config/` is mounted read-only from the checkout.

- **Routing.** Edit `config/routing.yaml`, `git pull` or both, then click **Reload** on
  the admin UI's Routing page, or wait about a second (every replica checks the file).
  An invalid file is refused, and the previous config keeps serving.
- **Prices.** A price change is a new file in `config/pricing/` named by
  `pricing:` in the routing file.

**Upgrades.**

```bash
git pull
sb up -d --build --wait     # migrations run first (setup), then replicas are replaced
```

Compose recreates the containers. Clients with a stream open on a replica being
replaced keep it for up to 25 s; new requests go to the replicas that are up.

**Backups.** Postgres holds everything that matters: teams, keys (as hashes), the
ledger, prompts, admin users and the audit log. Redis holds only counters, sessions and
the cache, which are rebuilt or refilled. A nightly dump:

```bash
# crontab -e
0 3 * * * cd /srv/switchboard && docker compose -f deploy/compose.prod.yaml --env-file deploy/.env.prod exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB" > /backups/switchboard-$(date +\%F).dump' && find deploy/backups -name '*.dump' -mtime +14 -delete
```

Dumps land in `deploy/backups/` (git-ignored). Copy them off the machine, and keep the
key pepper with them: a restored database is useless without it.

**Restore.**

```bash
sb stop gateway admin
sb exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' < deploy/backups/switchboard-2026-11-30.dump
sb start gateway admin
```

**Watching it.** Grafana has four provisioned dashboards (overview, reliability, cost,
gateway internals) and ten alert rules ([OBSERVABILITY.md](OBSERVABILITY.md)). To send
alerts somewhere, add a contact point in Grafana. Budget alerts go to
`SWITCHBOARD_ALERT_WEBHOOK_URL`.

**Monthly ledger partitions.** The ledger is partitioned by month. The gateway creates
upcoming partitions itself, so this needs no action. To shed old rows, drop old
partitions with `DROP TABLE usage_events_y2026m01`.

## Hardening checklist

- [ ] `SB_ADMIN_ALLOW` narrowed to the networks your administrators use.
- [ ] `deploy/.env.prod` is mode 600, and its secrets are also in your secrets manager.
- [ ] The VM's firewall allows only 22, 80 and 443 (plus 443/UDP).
- [ ] SSH by key only.
- [ ] Unused providers removed from `config/routing.yaml`, and the `fake-*` aliases too.
- [ ] Every team and key has a budget, so a leaked key has a ceiling.
- [ ] Backups run, and one restore has been tried.
- [ ] A Grafana contact point receives the alerts.

## Beyond one VM

The gateway is stateless and the admin API is a separate process, so the same images
scale out:

- **Gateway replicas** go on as many machines as needed, behind any load balancer that
  passes server-sent events through unbuffered.
- **Postgres and Redis** become managed services (with pgvector, and Redis 8 or Valkey).
  Point `SWITCHBOARD_DATABASE_URL` and `SWITCHBOARD_REDIS_URL` at them.
- **Traces and metrics.** Send traces to any OTLP endpoint
  (`SWITCHBOARD_OTLP_ENDPOINT`), and scrape `:9100/metrics` from each replica.
- **Kubernetes.** A Helm chart is the natural next step and is not part of this
  repository yet. The compose file maps onto it directly:
  - one Deployment each for the gateway, the admin API and the admin UI;
  - a Job for `setup`;
  - Secrets from `.env.prod`;
  - a ConfigMap for `config/`.
