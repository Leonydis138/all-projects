-- Human approval requires passed validation evidence for the exact immutable
-- proposal and patch digest. It is also blocked while any dispatch attempt for
-- that job remains active. Rejection remains available at any time. Migration
-- 020 serializes evidence insertion against the parent job decision lock.
CREATE OR REPLACE FUNCTION omnis.has_active_validation_dispatch(
  requested_tenant_id UUID,
  requested_job_id UUID
)
RETURNS BOOLEAN
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, omnis
AS $$
DECLARE
  session_tenant_id UUID;
  session_principal_id UUID;
BEGIN
  session_tenant_id := nullif(current_setting('omnis.tenant_id', true), '')::uuid;
  session_principal_id := nullif(current_setting('omnis.principal_id', true), '')::uuid;
  IF session_tenant_id IS NULL
     OR session_principal_id IS NULL
     OR session_tenant_id IS DISTINCT FROM requested_tenant_id
  THEN
    RAISE EXCEPTION 'active tenant and principal context is required';
  END IF;
  IF NOT EXISTS (
    SELECT 1
      FROM omnis.tenant_membership m
      JOIN omnis.principal p ON p.principal_id = m.principal_id
      JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
     WHERE m.tenant_id = requested_tenant_id
       AND m.principal_id = session_principal_id
       AND m.status = 'active'
       AND p.status = 'active'
       AND t.status = 'active'
  ) THEN
    RAISE EXCEPTION 'active tenant membership is required';
  END IF;
  RETURN EXISTS (
    SELECT 1
      FROM omnis.tenant_validation_dispatch d
     WHERE d.tenant_id = requested_tenant_id
       AND d.job_id = requested_job_id
       AND d.state IN ('prepared', 'publishing', 'published', 'running')
  );
END;
$$;

CREATE OR REPLACE FUNCTION omnis.require_passed_validation_before_job_approval()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, omnis
AS $$
DECLARE
  expected_patch_sha256 TEXT;
BEGIN
  IF OLD.status = 'proposed' AND NEW.status = 'approved' THEN
    IF omnis.has_active_validation_dispatch(OLD.tenant_id, OLD.job_id) THEN
      RAISE EXCEPTION 'approval is blocked while a validation dispatch is active';
    END IF;

    expected_patch_sha256 := encode(
      public.digest(convert_to(OLD.proposal ->> 'patch', 'UTF8'), 'sha256'),
      'hex'
    );

    IF NOT EXISTS (
      SELECT 1
        FROM omnis.tenant_engineering_validation
       WHERE tenant_id = OLD.tenant_id
         AND job_id = OLD.job_id
         AND status = 'passed'
         AND proposal_sha256 = OLD.proposal_sha256
         AND patch_sha256 = expected_patch_sha256
    ) THEN
      RAISE EXCEPTION
        'approval requires passed validation evidence for the exact proposal and patch';
    END IF;
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS tenant_engineering_job_approval_validation_guard
  ON omnis.tenant_engineering_job;
CREATE TRIGGER tenant_engineering_job_approval_validation_guard
  BEFORE UPDATE OF status ON omnis.tenant_engineering_job
  FOR EACH ROW EXECUTE FUNCTION omnis.require_passed_validation_before_job_approval();

REVOKE ALL ON FUNCTION omnis.has_active_validation_dispatch(UUID, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION omnis.require_passed_validation_before_job_approval() FROM PUBLIC;
COMMENT ON FUNCTION omnis.has_active_validation_dispatch(UUID, UUID) IS
  'Tenant-context-checked boolean query for active dispatch attempts; does not expose dispatch rows.';
COMMENT ON FUNCTION omnis.require_passed_validation_before_job_approval() IS
  'Blocks approval during active dispatch and requires passed digest-bound evidence; rejection is never blocked.';
