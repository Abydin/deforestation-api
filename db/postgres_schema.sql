-- Schema for the optional Postgres key store (deforestation_engine/keys_postgres.py, selected by KEYS_DATABASE_URL).
-- Run it ONCE, by the operator, as the project owner (the `postgres` role in the Supabase SQL editor). The app never runs it and
-- never creates anything: it assumes the schema and tables below exist. Safe to run again (everything is IF NOT EXISTS / guarded).
--
-- SECURITY, READ THIS:
--   * Do NOT add `deforestation` to Supabase's "Exposed schemas" (Project Settings > API). Keep it out of the Data API entirely.
--     Row level security and the revokes below are a second wall, not a reason to expose it.
--   * The app connects as the dedicated role `deforestation_api`, never as `postgres` or `service_role`.
--   * Use the Supabase pooler string on port 6543 (transaction mode) or the direct port 5432. The app disables server-side
--     prepared statements, so either works.
--
-- STEP 0, once, by hand, BEFORE this file (choose your own long random password; never commit it, never paste it into this file):
--     CREATE ROLE deforestation_api LOGIN PASSWORD '<choose-a-long-random-password>';
--   Rotate later with:  ALTER ROLE deforestation_api PASSWORD '<new-password>';
--   Then set KEYS_DATABASE_URL on the host (Render dashboard, as a secret) to a libpq string for that role, for example
--     postgresql://deforestation_api.<project-ref>:<password>@<pooler-host>:6543/postgres?sslmode=require
--   (the pooler wants the user as role.project-ref; the direct connection wants just the role).
--   Use sslmode=verify-full (with the provider's CA certificate on the host, sslrootcert=...) when you can; sslmode=require encrypts
--   but does not check who is answering. If the string names no sslmode at all, the app connects with sslmode=require.
--
-- STEP 2, once, by hand, AFTER this file: cap what a runaway or abused role can cost the database (run as the project owner; both are
--   safe to repeat, and they apply to NEW connections of the role, so they are not part of the idempotent script below):
--     ALTER ROLE deforestation_api SET statement_timeout = '5s';   -- no statement of this app needs longer; a stuck one is cancelled
--     ALTER ROLE deforestation_api CONNECTION LIMIT 10;            -- the app opens one short connection per call, 8 at a time at most
--   (CONNECTION LIMIT 10 leaves headroom over the app's 8 store threads, see STORE_THREADS in deforestation_engine/keys.py; keep it above that number.
--   Behind Supabase's pooler the limit applies to the pooler's server connections for this role.) Check with:
--     SELECT rolconnlimit, rolconfig FROM pg_roles WHERE rolname = 'deforestation_api';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'deforestation_api') THEN
        RAISE EXCEPTION 'create the role first: CREATE ROLE deforestation_api LOGIN PASSWORD ''<your password>''; (see STEP 0 at the top of this file)';
    END IF;
END
$$;

CREATE SCHEMA IF NOT EXISTS deforestation;

CREATE TABLE IF NOT EXISTS deforestation.keys (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    key_hash TEXT NOT NULL UNIQUE,          -- sha256 of the key; the key itself is never stored
    prefix TEXT NOT NULL,                   -- first 8 characters, for display
    label TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    credits_remaining BIGINT NOT NULL DEFAULT 0 CHECK (credits_remaining >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked BOOLEAN NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS keys_prefix_idx ON deforestation.keys (prefix);

CREATE TABLE IF NOT EXISTS deforestation.payments (
    reference TEXT PRIMARY KEY,             -- the Paystack checkout reference; also the idempotency record
    email TEXT NOT NULL,
    pack_id TEXT NOT NULL,
    credits BIGINT NOT NULL CHECK (credits > 0),
    amount_kobo BIGINT NOT NULL CHECK (amount_kobo > 0),
    currency TEXT NOT NULL,
    topup_key_id BIGINT,
    key_id BIGINT,
    status TEXT NOT NULL DEFAULT 'initiated',
    new_key BOOLEAN NOT NULL DEFAULT false,
    claimed BOOLEAN NOT NULL DEFAULT false,
    claim_hash TEXT NOT NULL DEFAULT '',    -- sha256 of the buyer's claim token
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    credited_at TIMESTAMPTZ
);

-- One row per successful keyed call. No request body, no coordinates, no IP.
CREATE TABLE IF NOT EXISTS deforestation.usage (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    key_id BIGINT NOT NULL REFERENCES deforestation.keys (id),
    endpoint TEXT NOT NULL,
    plots INTEGER NOT NULL CHECK (plots >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS usage_key_idx ON deforestation.usage (key_id, id DESC);

-- Row level security on every table. With RLS on and no policy for a role, that role sees nothing, so Supabase's public REST API
-- (anon / authenticated) can read nothing even if the schema were ever exposed. Only deforestation_api gets a policy.
ALTER TABLE deforestation.keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE deforestation.payments ENABLE ROW LEVEL SECURITY;
ALTER TABLE deforestation.usage ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS deforestation_api_all ON deforestation.keys;
CREATE POLICY deforestation_api_all ON deforestation.keys FOR ALL TO deforestation_api USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS deforestation_api_all ON deforestation.payments;
CREATE POLICY deforestation_api_all ON deforestation.payments FOR ALL TO deforestation_api USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS deforestation_api_all ON deforestation.usage;
CREATE POLICY deforestation_api_all ON deforestation.usage FOR ALL TO deforestation_api USING (true) WITH CHECK (true);

-- Privileges: nobody but the owner and deforestation_api. PUBLIC always exists; anon and authenticated exist on Supabase only,
-- so those revokes are guarded and the file also runs on a plain Postgres.
REVOKE ALL ON SCHEMA deforestation FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA deforestation FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA deforestation FROM PUBLIC;
DO $$
DECLARE r TEXT;
BEGIN
    FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format('REVOKE ALL ON SCHEMA deforestation FROM %I', r);
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA deforestation FROM %I', r);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA deforestation FROM %I', r);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA deforestation REVOKE ALL ON TABLES FROM %I', r);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA deforestation REVOKE ALL ON SEQUENCES FROM %I', r);
        END IF;
    END LOOP;
END
$$;

GRANT USAGE ON SCHEMA deforestation TO deforestation_api;
-- No DELETE, no TRUNCATE, no DDL: the app only reads, inserts and updates.
GRANT SELECT, INSERT, UPDATE ON deforestation.keys, deforestation.payments, deforestation.usage TO deforestation_api;
-- The id columns are identity columns (Postgres does not check sequence privileges for those inserts); this is for completeness.
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA deforestation TO deforestation_api;
