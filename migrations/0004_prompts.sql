-- Phase 7: the prompt registry (PLAN.md §9.1, §12).
-- Applied by `switchboard migrate`; never edit a migration after it has been applied.

CREATE TABLE prompts (
  id          uuid PRIMARY KEY,
  name        text NOT NULL UNIQUE CHECK (name ~ '^[a-z0-9][a-z0-9._-]{0,63}$'),
  description text,
  created_by  text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now()
);

-- Immutable: a version is never changed or removed (the trigger below refuses it).
CREATE TABLE prompt_versions (
  prompt_id  uuid NOT NULL REFERENCES prompts (id),
  version    integer NOT NULL CHECK (version > 0),
  template   jsonb NOT NULL,                       -- [{"role": ..., "content": "... {{var}} ..."}]
  variables  text[] NOT NULL,                      -- the placeholders it uses, sorted
  note       text,
  created_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (prompt_id, version)
);

CREATE FUNCTION switchboard_prompt_versions_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'prompt versions are immutable; create a new version instead';
END;
$$;

CREATE TRIGGER prompt_versions_immutable
  BEFORE UPDATE OR DELETE ON prompt_versions
  FOR EACH ROW EXECUTE FUNCTION switchboard_prompt_versions_immutable();

-- Movable pointers ("production", "staging") to a version.
CREATE TABLE prompt_labels (
  prompt_id  uuid NOT NULL,
  label      text NOT NULL CHECK (label ~ '^[a-z0-9][a-z0-9._-]{0,31}$'),
  version    integer NOT NULL,
  updated_by text NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (prompt_id, label),
  FOREIGN KEY (prompt_id, version) REFERENCES prompt_versions (prompt_id, version)
);

-- Cost and latency by prompt version, from the ledger.
CREATE INDEX usage_events_prompt ON usage_events (prompt_name, prompt_version, created_at)
  WHERE prompt_name IS NOT NULL;
