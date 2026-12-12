-- Narrow, one-attempt claim capability for CircleCI workers.
-- The API's dedicated claim login receives membership in the NOLOGIN role
-- below; it gets no direct worker-control table access.
DO $roles$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname = current_user AND rolbypassrls
    ) THEN
        RAISE EXCEPTION 'migration 039 requires a BYPASSRLS migration owner';
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_worker_claim'
    ) THEN
        CREATE ROLE omnis_validation_worker_claim
            NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
    ELSIF EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname = 'omnis_validation_worker_claim'
          AND (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolbypassrls)
    ) THEN
        RAISE EXCEPTION 'omnis_validation_worker_claim exists with unsafe role attributes';
    END IF;
END;
$roles$;

CREATE OR REPLACE FUNCTION omnis.claim_validation_dispatch_by_attempt(
    p_attempt_id UUID,
    p_worker_id TEXT
)
RETURNS TABLE (
    tenant_id UUID,
    job_id UUID,
    attempt_id UUID,
    worker_id TEXT,
    manifest_sha256 CHAR(64),
    signed_manifest JSONB,
    state TEXT
)
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $function$
DECLARE
    matching_rows BIGINT;
BEGIN
    IF p_attempt_id IS NULL
       OR p_worker_id IS NULL
       OR p_worker_id !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$' THEN
        RETURN;
    END IF;

    -- attempt_id is tenant-scoped, not globally unique. Fail closed unless
    -- exactly one published row matches both the signed attempt and worker.
    SELECT count(*)
      INTO matching_rows
      FROM omnis.tenant_validation_dispatch AS dispatch
     WHERE dispatch.attempt_id = p_attempt_id
       AND dispatch.worker_id = p_worker_id
       AND dispatch.state = 'published'
       AND jsonb_typeof(dispatch.signed_manifest->'payload') = 'object'
       AND dispatch.signed_manifest->'payload'->>'tenant_id' = dispatch.tenant_id::TEXT
       AND dispatch.signed_manifest->'payload'->>'job_id' = dispatch.job_id::TEXT
       AND dispatch.signed_manifest->'payload'->>'attempt_id' = dispatch.attempt_id::TEXT
       AND dispatch.signed_manifest->'payload'->>'audience' = dispatch.worker_id;

    IF matching_rows <> 1 THEN
        RETURN;
    END IF;

    RETURN QUERY
    UPDATE omnis.tenant_validation_dispatch AS dispatch
       SET state = 'running',
           started_at = clock_timestamp()
     WHERE dispatch.attempt_id = p_attempt_id
       AND dispatch.worker_id = p_worker_id
       AND dispatch.state = 'published'
       AND jsonb_typeof(dispatch.signed_manifest->'payload') = 'object'
       AND dispatch.signed_manifest->'payload'->>'tenant_id' = dispatch.tenant_id::TEXT
       AND dispatch.signed_manifest->'payload'->>'job_id' = dispatch.job_id::TEXT
       AND dispatch.signed_manifest->'payload'->>'attempt_id' = dispatch.attempt_id::TEXT
       AND dispatch.signed_manifest->'payload'->>'audience' = dispatch.worker_id
    RETURNING dispatch.tenant_id,
              dispatch.job_id,
              dispatch.attempt_id,
              dispatch.worker_id,
              dispatch.manifest_sha256,
              dispatch.signed_manifest,
              dispatch.state;
END;
$function$;

REVOKE ALL ON FUNCTION omnis.claim_validation_dispatch_by_attempt(UUID, TEXT) FROM PUBLIC;
REVOKE ALL ON omnis.tenant_validation_dispatch FROM omnis_validation_worker_claim;
REVOKE ALL ON omnis.tenant_validation_dispatch_queue FROM omnis_validation_worker_claim;

GRANT USAGE ON SCHEMA omnis TO omnis_validation_worker_claim;
GRANT EXECUTE ON FUNCTION omnis.claim_validation_dispatch_by_attempt(UUID, TEXT)
    TO omnis_validation_worker_claim;
GRANT EXECUTE ON FUNCTION omnis.consume_validation_worker_credential(UUID, TIMESTAMPTZ)
    TO omnis_validation_worker_claim;

COMMENT ON FUNCTION omnis.claim_validation_dispatch_by_attempt(UUID, TEXT) IS
 'Atomically claims exactly one published tenant-scoped dispatch by signed attempt UUID and authenticated worker ID; returns only that attempt manifest and exposes no table privileges.';
