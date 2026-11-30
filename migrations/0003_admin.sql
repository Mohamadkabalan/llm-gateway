-- Phase 6: admin users and the audit log (PLAN.md §9.1, §11).
-- Applied by `switchboard migrate`; never edit a migration after it has been applied.

CREATE TABLE admin_users (
  id            uuid PRIMARY KEY,
  username      text NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9][a-z0-9._-]{1,62}$'),
  password_hash text NOT NULL,                                     -- argon2id
  disabled      boolean NOT NULL DEFAULT false,
  created_at    timestamptz NOT NULL DEFAULT now(),
  last_login_at timestamptz
);

-- Every admin change and every login attempt. Append-only: nothing updates or deletes rows.
CREATE TABLE audit_log (
  id      bigserial PRIMARY KEY,
  at      timestamptz NOT NULL DEFAULT now(),
  actor   text NOT NULL,                                           -- admin username, or "cli"
  action  text NOT NULL,                                           -- e.g. key.create, login.failure
  target  text,                                                    -- what it acted on
  details jsonb NOT NULL DEFAULT '{}',
  ip      text
);

CREATE INDEX audit_log_at ON audit_log (at DESC);

-- The admin UI pages through recent requests across every team, newest first.
CREATE INDEX usage_events_time ON usage_events (created_at DESC);
