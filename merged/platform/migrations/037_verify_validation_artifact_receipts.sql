-- Bind every worker artifact download to the durable scheduler upload receipt.
-- The artifact service receives a boolean-only capability, never table access.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname = current_user AND rolbypassrls
    ) THEN
        RAISE EXCEPTION
            'migration 037 requires a BYPASSRLS migration owner for the SECURITY DEFINER receipt verifier';
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION omnis.authorize_validation_artifact_receipt(
    p_attempt_id UUID,
    p_worker_id TEXT,
    p_artifact_name TEXT,
    p_sha256 TEXT,
    p_size_bytes BIGINT
)
RETURNS BOOLEAN
LANGUAGE SQL
STABLE
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $function$
    SELECT count(d.attempt_id) = 1
       AND count(r.artifact_name) = 1
       AND bool_and(
           d.worker_id = p_worker_id
           AND d.state IN ('published', 'running')
           AND r.sha256 = p_sha256
           AND r.size_bytes = p_size_bytes
       )
      FROM omnis.tenant_validation_dispatch AS d
      LEFT JOIN omnis.tenant_validation_artifact_receipt AS r
        ON r.tenant_id = d.tenant_id
       AND r.attempt_id = d.attempt_id
       AND r.artifact_name = p_artifact_name
     WHERE d.attempt_id = p_attempt_id
       AND p_worker_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'
       AND p_artifact_name IN ('snapshot.tar', 'patch.diff')
       AND p_sha256 ~ '^[0-9a-f]{64}$'
       AND p_size_bytes BETWEEN 1 AND 134217728
$function$;

REVOKE ALL ON FUNCTION omnis.authorize_validation_artifact_receipt(UUID, TEXT, TEXT, TEXT, BIGINT) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_artifact_service'
    ) THEN
        EXECUTE 'GRANT USAGE ON SCHEMA omnis TO omnis_validation_artifact_service';
        EXECUTE 'GRANT EXECUTE ON FUNCTION omnis.authorize_validation_artifact_receipt(UUID, TEXT, TEXT, TEXT, BIGINT) TO omnis_validation_artifact_service';
    END IF;
END;
$$;

COMMENT ON FUNCTION omnis.authorize_validation_artifact_receipt(UUID, TEXT, TEXT, TEXT, BIGINT) IS
 'Returns true only when one globally unique published/running dispatch and its immutable receipt match the exact worker, artifact name, SHA-256, and size. Exposes no tenant/job data; executable only by the dedicated artifact service role.';
