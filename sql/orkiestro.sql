-- Orkiestro system schema. Idempotent. Apply with orkiestro.db.migrate() (it sets the
-- ork.reader_password / ork.executor_password session settings used below).

CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS orkiestro;

-- Roles ---------------------------------------------------------------------
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['ork_reader', 'ork_executor'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      BEGIN
        EXECUTE format('CREATE ROLE %I LOGIN', r);
      EXCEPTION WHEN insufficient_privilege THEN
        RAISE EXCEPTION 'cannot CREATE ROLE %: the database user lacks CREATEROLE. Run sql/orkiestro.sql as a user that can create roles.', r;
      END;
    END IF;
  END LOOP;
  EXECUTE format('ALTER ROLE ork_reader LOGIN PASSWORD %L', current_setting('ork.reader_password'));
  EXECUTE format('ALTER ROLE ork_executor LOGIN PASSWORD %L', current_setting('ork.executor_password'));
END $$;

ALTER ROLE ork_reader SET statement_timeout = '5s';
ALTER ROLE ork_reader SET default_transaction_read_only = on;
ALTER ROLE ork_executor SET statement_timeout = '30s';

-- Tables --------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS orkiestro.requests (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    identifiers  jsonb NOT NULL,
    regime       text NOT NULL CHECK (regime IN ('GDPR', 'CCPA')),
    received_at  timestamptz NOT NULL DEFAULT now(),
    due_at       timestamptz NOT NULL,
    status       text NOT NULL DEFAULT 'queued'
);

CREATE TABLE IF NOT EXISTS orkiestro.runs (
    run_id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id  uuid NOT NULL REFERENCES orkiestro.requests(id),
    status      text NOT NULL DEFAULT 'queued',
    round       int NOT NULL DEFAULT 1,
    tokens_in   bigint NOT NULL DEFAULT 0,
    tokens_out  bigint NOT NULL DEFAULT 0,
    cost_usd    double precision NOT NULL DEFAULT 0,
    latency_ms  bigint NOT NULL DEFAULT 0,
    llm_calls   int NOT NULL DEFAULT 0,
    tool_calls  int NOT NULL DEFAULT 0,
    error       text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS orkiestro.jobs (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id uuid NOT NULL REFERENCES orkiestro.requests(id),
    run_id     uuid NOT NULL REFERENCES orkiestro.runs(run_id),
    kind       text NOT NULL DEFAULT 'run',
    status     text NOT NULL DEFAULT 'queued',
    attempts   int NOT NULL DEFAULT 0,
    run_after  timestamptz NOT NULL DEFAULT now(),
    locked_at  timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS jobs_queue_idx ON orkiestro.jobs (status, run_after);

CREATE TABLE IF NOT EXISTS orkiestro.trace_steps (
    id         bigserial PRIMARY KEY,
    run_id     uuid NOT NULL REFERENCES orkiestro.runs(run_id),
    seq        int NOT NULL,
    agent      text NOT NULL,
    kind       text NOT NULL,
    summary    text NOT NULL CHECK (char_length(summary) <= 160),
    input      jsonb NOT NULL DEFAULT '{}',
    output     jsonb NOT NULL DEFAULT '{}',
    tokens_in  int NOT NULL DEFAULT 0,
    tokens_out int NOT NULL DEFAULT 0,
    cost_usd   double precision NOT NULL DEFAULT 0,
    latency_ms int NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, seq)
);

CREATE TABLE IF NOT EXISTS orkiestro.hits (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id        uuid NOT NULL REFERENCES orkiestro.runs(run_id),
    store         text NOT NULL DEFAULT 'postgres',
    locator       text NOT NULL,
    matched_value text,
    path          text NOT NULL,
    verdict       text CHECK (verdict IN ('match', 'decoy', 'uncertain')),
    confidence    double precision,
    evidence      jsonb NOT NULL DEFAULT '[]',
    decided_by    text,
    round         int NOT NULL DEFAULT 1,
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, locator)
);

ALTER TABLE orkiestro.hits ADD COLUMN IF NOT EXISTS found_by text NOT NULL DEFAULT 'rules';

CREATE TABLE IF NOT EXISTS orkiestro.plans (
    plan_id    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id     uuid NOT NULL REFERENCES orkiestro.runs(run_id),
    round      int NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS orkiestro.plan_items (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    plan_id         uuid NOT NULL REFERENCES orkiestro.plans(plan_id),
    hit_id          uuid REFERENCES orkiestro.hits(id),
    locator         text NOT NULL,
    action          text NOT NULL CHECK (action IN ('delete_row', 'redact_columns', 'delete_chunk', 'retain_legal_hold', 'redact_file_line')),
    columns         text[] NOT NULL DEFAULT '{}',
    reason          text NOT NULL DEFAULT '',
    added_by        text NOT NULL CHECK (added_by IN ('llm', 'rule')),
    idempotency_key text NOT NULL UNIQUE,
    ordering        int NOT NULL DEFAULT 0,
    status          text NOT NULL DEFAULT 'planned' CHECK (status IN ('planned', 'done', 'skipped', 'failed'))
);

CREATE TABLE IF NOT EXISTS orkiestro.approvals (
    plan_id      uuid PRIMARY KEY REFERENCES orkiestro.plans(plan_id),
    approved_by  text NOT NULL,
    plan_sha256  text NOT NULL,
    approved_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS orkiestro.reports (
    run_id    uuid PRIMARY KEY REFERENCES orkiestro.runs(run_id),
    body      jsonb NOT NULL,
    signature text
);

CREATE TABLE IF NOT EXISTS orkiestro.ledger (
    seq        bigserial PRIMARY KEY,
    prev_hash  text NOT NULL,
    entry      jsonb NOT NULL,
    entry_hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Ledger: hash chain, append-only ----------------------------------------------
CREATE OR REPLACE FUNCTION orkiestro.ledger_chain() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE prev text;
BEGIN
  PERFORM pg_advisory_xact_lock(727001);
  SELECT entry_hash INTO prev FROM orkiestro.ledger ORDER BY seq DESC LIMIT 1;
  NEW.prev_hash := coalesce(prev, repeat('0', 64));
  NEW.entry_hash := encode(sha256(convert_to(NEW.prev_hash || NEW.entry::text, 'UTF8')), 'hex');
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION orkiestro.ledger_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'orkiestro.ledger is append-only';
END $$;

DROP TRIGGER IF EXISTS ledger_chain ON orkiestro.ledger;
CREATE TRIGGER ledger_chain BEFORE INSERT ON orkiestro.ledger
  FOR EACH ROW EXECUTE FUNCTION orkiestro.ledger_chain();
DROP TRIGGER IF EXISTS ledger_immutable ON orkiestro.ledger;
CREATE TRIGGER ledger_immutable BEFORE UPDATE OR DELETE ON orkiestro.ledger
  FOR EACH ROW EXECUTE FUNCTION orkiestro.ledger_immutable();
DROP TRIGGER IF EXISTS ledger_immutable_truncate ON orkiestro.ledger;
CREATE TRIGGER ledger_immutable_truncate BEFORE TRUNCATE ON orkiestro.ledger
  FOR EACH STATEMENT EXECUTE FUNCTION orkiestro.ledger_immutable();

DO $$ BEGIN
  EXECUTE format('REVOKE UPDATE, DELETE, TRUNCATE ON orkiestro.ledger FROM PUBLIC, %I', current_user);
END $$;

-- Returns NULL when the chain verifies, else the first bad seq.
CREATE OR REPLACE FUNCTION orkiestro.verify_ledger() RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE r record; prev text := repeat('0', 64);
BEGIN
  FOR r IN SELECT * FROM orkiestro.ledger ORDER BY seq LOOP
    IF r.prev_hash <> prev
       OR r.entry_hash <> encode(sha256(convert_to(r.prev_hash || r.entry::text, 'UTF8')), 'hex') THEN
      RETURN r.seq;
    END IF;
    prev := r.entry_hash;
  END LOOP;
  RETURN NULL;
END $$;

-- Plan hash --------------------------------------------------------------------
CREATE OR REPLACE FUNCTION orkiestro.plan_hash(p_plan_id uuid) RETURNS text
LANGUAGE sql STABLE AS $$
  SELECT encode(sha256(convert_to(coalesce(string_agg(
           locator || '|' || action || '|' || array_to_string(columns, ',') || '|' || idempotency_key,
           E'\n' ORDER BY locator, action, idempotency_key), ''), 'UTF8')), 'hex')
  FROM orkiestro.plan_items WHERE plan_id = p_plan_id
$$;

-- The only write path into sandbox -------------------------------------------------
CREATE OR REPLACE FUNCTION orkiestro.apply_plan_item(p_item_id uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  it orkiestro.plan_items%ROWTYPE;
  appr text; cur text;
  tbl text; pk text; col text; sets text[] := '{}'; v text; n bigint;
  is_text boolean; is_null boolean; is_uniq boolean;
BEGIN
  SELECT * INTO it FROM orkiestro.plan_items WHERE id = p_item_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'plan item % not found', p_item_id; END IF;
  IF it.status = 'done' THEN RETURN 'already_done'; END IF;

  SELECT plan_sha256 INTO appr FROM orkiestro.approvals WHERE plan_id = it.plan_id;
  IF appr IS NULL THEN RAISE EXCEPTION 'write blocked: plan not approved'; END IF;
  cur := orkiestro.plan_hash(it.plan_id);
  IF cur <> appr THEN RAISE EXCEPTION 'write blocked: plan changed after approval'; END IF;

  IF it.action <> 'retain_legal_hold' THEN
    IF it.locator !~ '^pg:sandbox\.[a-z_]+:[0-9]+$' THEN
      RAISE EXCEPTION 'bad locator %', it.locator;
    END IF;
    tbl := split_part(split_part(it.locator, ':', 2), '.', 2);
    pk := split_part(it.locator, ':', 3);
    IF NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace s ON s.oid = c.relnamespace
                   WHERE s.nspname = 'sandbox' AND c.relname = tbl AND c.relkind = 'r') THEN
      RAISE EXCEPTION 'unknown sandbox table %', tbl;
    END IF;

    IF it.action IN ('delete_row', 'delete_chunk') THEN
      EXECUTE format('DELETE FROM sandbox.%I WHERE id = $1', tbl) USING pk::bigint;
    ELSIF it.action = 'redact_columns' THEN
      IF coalesce(array_length(it.columns, 1), 0) = 0 THEN RAISE EXCEPTION 'redact_columns needs columns'; END IF;
      FOREACH col IN ARRAY it.columns LOOP
        SELECT NOT a.attnotnull, a.atttypid IN ('text'::regtype, 'varchar'::regtype),
               EXISTS (SELECT 1 FROM pg_index i WHERE i.indrelid = a.attrelid AND i.indisunique
                       AND i.indnatts = 1 AND i.indkey[0] = a.attnum)
          INTO is_null, is_text, is_uniq
          FROM pg_attribute a
         WHERE a.attrelid = format('sandbox.%I', tbl)::regclass AND a.attname = col
           AND a.attnum > 0 AND NOT a.attisdropped;
        IF NOT FOUND THEN RAISE EXCEPTION 'unknown column %.%', tbl, col; END IF;
        IF is_null AND NOT is_uniq THEN
          v := 'NULL';
        ELSIF NOT is_text THEN
          RAISE EXCEPTION 'cannot redact non-text NOT NULL/UNIQUE column %.%', tbl, col;
        ELSIF col LIKE '%email%' THEN
          v := format('%L || id::text || %L', 'redacted-', '@invalid.example');
        ELSIF is_uniq THEN
          v := format('%L || id::text || %L', '[redacted-', ']');
        ELSE
          v := quote_literal('[redacted]');
        END IF;
        sets := sets || format('%I = %s', col, v);
      END LOOP;
      EXECUTE format('UPDATE sandbox.%I SET %s WHERE id = $1', tbl, array_to_string(sets, ', ')) USING pk::bigint;
    END IF;
  END IF;

  UPDATE orkiestro.plan_items SET status = 'done' WHERE id = it.id;
  INSERT INTO orkiestro.ledger (entry) VALUES (jsonb_build_object(
    'item_id', it.id, 'plan_id', it.plan_id, 'locator', it.locator, 'action', it.action,
    'columns', to_jsonb(it.columns), 'plan_sha256', appr));
  RETURN 'applied';
END $$;

-- Re-applies grants on sandbox (the generator drops and recreates the schema).
CREATE OR REPLACE FUNCTION orkiestro.grant_sandbox() RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  IF to_regnamespace('sandbox') IS NULL THEN RETURN; END IF;
  GRANT USAGE ON SCHEMA sandbox TO ork_reader;
  GRANT SELECT ON ALL TABLES IN SCHEMA sandbox TO ork_reader;
END $$;

-- Databases created before Phase 4 carry the old action constraint.
ALTER TABLE orkiestro.plan_items DROP CONSTRAINT IF EXISTS plan_items_action_check;
ALTER TABLE orkiestro.plan_items ADD CONSTRAINT plan_items_action_check
  CHECK (action IN ('delete_row', 'redact_columns', 'delete_chunk', 'retain_legal_hold', 'redact_file_line'));

-- Export files are not in Postgres: this applies the same approval and plan-hash check as
-- apply_plan_item, marks the item done and writes the ledger entry. Python edits the file afterwards.
CREATE OR REPLACE FUNCTION orkiestro.authorize_plan_item(p_item_id uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE it orkiestro.plan_items%ROWTYPE; appr text;
BEGIN
  SELECT * INTO it FROM orkiestro.plan_items WHERE id = p_item_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'plan item % not found', p_item_id; END IF;
  SELECT plan_sha256 INTO appr FROM orkiestro.approvals WHERE plan_id = it.plan_id;
  IF appr IS NULL THEN RAISE EXCEPTION 'write blocked: plan not approved'; END IF;
  IF orkiestro.plan_hash(it.plan_id) <> appr THEN RAISE EXCEPTION 'write blocked: plan changed after approval'; END IF;
  IF it.action <> 'redact_file_line' OR it.locator !~ '^file:[^:]+:[0-9]+$' THEN
    RAISE EXCEPTION 'not a file item: % %', it.action, it.locator;
  END IF;
  IF it.status = 'done' THEN RETURN 'already_done'; END IF;
  UPDATE orkiestro.plan_items SET status = 'done' WHERE id = it.id;
  INSERT INTO orkiestro.ledger (entry) VALUES (jsonb_build_object(
    'item_id', it.id, 'plan_id', it.plan_id, 'locator', it.locator, 'action', it.action,
    'columns', to_jsonb(it.columns), 'plan_sha256', appr));
  RETURN 'authorized';
END $$;

-- Privileges --------------------------------------------------------------------
REVOKE ALL ON SCHEMA orkiestro FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA orkiestro FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA orkiestro FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA orkiestro FROM PUBLIC;
REVOKE ALL ON SCHEMA orkiestro FROM ork_reader, ork_executor;
REVOKE ALL ON ALL TABLES IN SCHEMA orkiestro FROM ork_reader, ork_executor;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA orkiestro FROM ork_reader, ork_executor;
GRANT USAGE ON SCHEMA orkiestro TO ork_executor;
GRANT EXECUTE ON FUNCTION orkiestro.apply_plan_item(uuid) TO ork_executor;
GRANT EXECUTE ON FUNCTION orkiestro.authorize_plan_item(uuid) TO ork_executor;
SELECT orkiestro.grant_sandbox();
