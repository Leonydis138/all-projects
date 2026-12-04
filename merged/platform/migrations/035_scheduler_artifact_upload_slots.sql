-- Prepared-attempt scheduler artifact ingress with per-artifact replay protection.
-- The scheduler bearer credential is signed and short-lived; this table stores
-- only its random token UUID and a bounded upload slot, never the bearer token.
DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname = current_user AND rolbypassrls
    ) THEN
        RAISE EXCEPTION
            'migration 035 requires a BYPASSRLS migration owner for the SECURITY DEFINER upload gate';
    END IF;
END;
$migration$;

CREATE TABLE IF NOT EXISTS omnis.validation_scheduler_artifact_upload_slot (
    token_id UUID NOT NULL,
    artifact_name TEXT NOT NULL CHECK (artifact_name IN ('snapshot.tar', 'patch.diff')),
    attempt_id UUID NOT NULL,
    worker_id TEXT NOT NULL CHECK (worker_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'),
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (token_id, artifact_name)
);

CREATE INDEX IF NOT EXISTS validation_scheduler_artifact_upload_slot_expiry_idx
    ON omnis.validation_scheduler_artifact_upload_slot (expires_at);

ALTER TABLE omnis.validation_scheduler_artifact_upload_slot ENABLE ROW LEVEL SECURITY;
ALTER TABLE omnis.validation_scheduler_artifact_upload_slot FORCE ROW LEVEL SECURITY;
REVOKE ALL ON omnis.validation_scheduler_artifact_upload_slot FROM PUBLIC;

CREATE OR REPLACE FUNCTION omnis.consume_validation_scheduler_artifact_upload(
    p_token_id UUID,
    p_attempt_id UUID,
    p_worker_id TEXT,
    p_artifact_name TEXT,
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
    matched_rows BIGINT;
    identity_matches BOOLEAN;
    inserted_rows BIGINT;
    current_time_utc TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF p_token_id IS NULL OR p_attempt_id IS NULL
       OR p_worker_id IS NULL
       OR p_worker_id !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'
       OR p_artifact_name IS NULL
       OR p_artifact_name NOT IN ('snapshot.tar', 'patch.diff')
       OR p_expires_at IS NULL
       OR p_expires_at <= current_time_utc
       OR p_expires_at > current_time_utc + INTERVAL '5 minutes' THEN
        RETURN FALSE;
    END IF;

    -- Serialize against prepared -> publishing and lock every row sharing this
    -- tenant-scoped attempt UUID. Cross-tenant collisions are denied.
    PERFORM 1
      FROM omnis.tenant_validation_dispatch AS d
     WHERE d.attempt_id = p_attempt_id
     FOR UPDATE;

    SELECT count(*),
           bool_and(d.worker_id = p_worker_id AND d.state = 'prepared')
      INTO matched_rows, identity_matches
      FROM omnis.tenant_validation_dispatch AS d
     WHERE d.attempt_id = p_attempt_id;

    IF matched_rows <> 1 OR identity_matches IS DISTINCT FROM TRUE THEN
        RETURN FALSE;
    END IF;

    -- One signed credential may upload snapshot.tar and patch.diff exactly
    -- once each. A duplicate request for either artifact is rejected.
    INSERT INTO omnis.validation_scheduler_artifact_upload_slot
        (token_id, artifact_name, attempt_id, worker_id, expires_at)
    VALUES
        (p_token_id, p_artifact_name, p_attempt_id, p_worker_id, p_expires_at)
    ON CONFLICT (token_id, artifact_name) DO NOTHING;

    GET DIAGNOSTICS inserted_rows = ROW_COUNT;
    RETURN inserted_rows = 1;
END;
$function$;

REVOKE ALL ON FUNCTION omnis.consume_validation_scheduler_artifact_upload(UUID, UUID, TEXT, TEXT, TIMESTAMPTZ) FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_artifact_service'
    ) THEN
        EXECUTE 'GRANT USAGE ON SCHEMA omnis TO omnis_validation_artifact_service';
        EXECUTE 'GRANT EXECUTE ON FUNCTION omnis.consume_validation_scheduler_artifact_upload(UUID, UUID, TEXT, TEXT, TIMESTAMPTZ) TO omnis_validation_artifact_service';
    END IF;
END;
$$;

COMMENT ON FUNCTION omnis.consume_validation_scheduler_artifact_upload(UUID, UUID, TEXT, TEXT, TIMESTAMPTZ) IS
 'Atomically authorizes a globally unique prepared attempt assigned to the credential worker and consumes one immutable artifact-name slot for a signed short-lived scheduler credential. Returns boolean only.';
