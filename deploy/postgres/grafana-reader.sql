-- A read-only role for Grafana's ledger datasource (production; docs/DEPLOY.md).
-- Run by the `grafana-db-role` one-shot in compose.prod.yaml on every `up`, so it is
-- idempotent and picks up a changed password:
--   psql -v reader_password=... -f grafana-reader.sql
-- It can read the ledger and team names and nothing else: no keys, no admin users, no
-- audit log, no prompts.
SELECT format('CREATE ROLE grafana_reader LOGIN PASSWORD %L', :'reader_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'grafana_reader') \gexec
SELECT format('ALTER ROLE grafana_reader WITH LOGIN PASSWORD %L', :'reader_password') \gexec

ALTER ROLE grafana_reader SET default_transaction_read_only = on;
ALTER ROLE grafana_reader SET statement_timeout = '30s';
SELECT format('GRANT CONNECT ON DATABASE %I TO grafana_reader', current_database()) \gexec
GRANT USAGE ON SCHEMA public TO grafana_reader;
-- The ledger is partitioned by month; reading through the parent covers every partition.
GRANT SELECT ON usage_events, teams TO grafana_reader;
