-- Durable one-use replay protection for signed worker claim credentials.
-- Store only the random token UUID and expiry, never the bearer credential.
DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname = current_user AND rolbypassrls
    ) THEN
        RAISE EXCEPTION
            'migration 038 requires a BYPASSRLS migration owner for the SECURITY DEFINER replay gate';
    END IF;
END;
$migration$;

CREATE TABLE IF NOT EXISTS omnis.validation_worker_credential_consumption (
    token_id UUID PRIMARY KEY,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX IF NOT EXISTS validation_worker_credential_consumption_expiry_idx
    ON omnis.validation_worker_credential_consumption (expires_at);

REVOKE ALL ON omnis.validation_worker_credential_consumption FROM PUBLIC;

CREATE OR REPLACE FUNCTION omnis.consume_validation_worker_credential(
    p_token_id UUID,
    p_expires_at TIMESTAMPTZ
)
RETURNS BOOLEAN
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $function$
DECLARE
    inserted_rows BIGINT;
    current_time_utc TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF p_token_id IS NULL
       OR p_expires_at IS NULL
       OR p_expires_at <= current_time_utc
       OR p_expires_at > current_time_utc + INTERVAL '5 minutes' THEN
        RETURN FALSE;
    END IF;

    -- Bounded opportunistic retention: expired credentials are rejected by
    -- the verifier long before this one-day cleanup horizon.
    WITH expired AS (
        SELECT ctid
          FROM omnis.validation_worker_credential_consumption
         WHERE expires_at < current_time_utc - INTERVAL '1 day'
         ORDER BY expires_at
         LIMIT 500
    )
    DELETE FROM omnis.validation_worker_credential_consumption AS stored
     USING expired
     WHERE stored.ctid = expired.ctid;

    INSERT INTO omnis.validation_worker_credential_consumption
        (token_id, expires_at)
    VALUES
        (p_token_id, p_expires_at)
    ON CONFLICT (token_id) DO NOTHING;

    GET DIAGNOSTICS inserted_rows = ROW_COUNT;
    RETURN inserted_rows = 1;
END;
$function$;

REVOKE ALL ON FUNCTION omnis.consume_validation_worker_credential(UUID, TIMESTAMPTZ) FROM PUBLIC;

DO $grant$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_scheduler') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA omnis TO omnis_validation_scheduler';
        EXECUTE 'GRANT EXECUTE ON FUNCTION omnis.consume_validation_worker_credential(UUID, TIMESTAMPTZ) TO omnis_validation_scheduler';
    END IF;
END;
$grant$;

COMMENT ON FUNCTION omnis.consume_validation_worker_credential(UUID, TIMESTAMPTZ) IS
 'Atomically consumes a signed worker credential token UUID once, with bounded expiry. Returns boolean only and stores no bearer token.';
