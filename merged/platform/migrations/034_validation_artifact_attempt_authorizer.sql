-- Narrow, non-disclosing authorization primitive for the artifact-transfer service.
-- The credential contains only worker_id + attempt_id. Resolve that pair against
-- the authoritative dispatch ledger without exposing tenant/job identifiers.
-- Because attempt_id is unique only within a tenant, require exactly one global
-- match; any cross-tenant collision fails closed rather than selecting a row.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname = current_user AND rolbypassrls
    ) THEN
        RAISE EXCEPTION
            'migration 034 requires a BYPASSRLS migration owner for the SECURITY DEFINER authorizer';
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION omnis.authorize_validation_artifact_transfer(
    p_attempt_id UUID,
    p_worker_id TEXT
)
RETURNS BOOLEAN
LANGUAGE SQL
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, omnis
SET row_security = off
AS $function$
    SELECT count(*) = 1
       AND bool_and(
           d.worker_id = p_worker_id
           AND d.state IN ('published', 'running')
       )
    FROM omnis.tenant_validation_dispatch AS d
    WHERE d.attempt_id = p_attempt_id
$function$;

REVOKE ALL ON FUNCTION omnis.authorize_validation_artifact_transfer(UUID, TEXT) FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname = 'omnis_validation_artifact_service'
    ) THEN
        EXECUTE 'GRANT USAGE ON SCHEMA omnis TO omnis_validation_artifact_service';
        EXECUTE 'GRANT EXECUTE ON FUNCTION omnis.authorize_validation_artifact_transfer(UUID, TEXT) TO omnis_validation_artifact_service';
    END IF;
END;
$$;

COMMENT ON FUNCTION omnis.authorize_validation_artifact_transfer(UUID, TEXT) IS
 'Returns true only for one globally unique attempt assigned to the supplied worker while dispatch state is published or running. Exposes no tenant/job data; executable only by the dedicated artifact service role.';
