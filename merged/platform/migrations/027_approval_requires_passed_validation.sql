-- Human approval is permitted only after the latest validation evidence passes
-- for the exact immutable proposal and patch digest. Rejection remains available
-- at any time. The job row is already locked by the UPDATE; migration 020 makes
-- evidence insertion take FOR SHARE on that same row, serializing the two paths.
CREATE OR REPLACE FUNCTION omnis.require_passed_validation_before_job_approval()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  latest_status TEXT;
  latest_proposal_sha256 CHAR(64);
  latest_patch_sha256 CHAR(64);
  expected_patch_sha256 TEXT;
BEGIN
  IF OLD.status = 'proposed' AND NEW.status = 'approved' THEN
    expected_patch_sha256 := encode(
      public.digest(convert_to(OLD.proposal ->> 'patch', 'UTF8'), 'sha256'),
      'hex'
    );

    SELECT status, proposal_sha256, patch_sha256
      INTO latest_status, latest_proposal_sha256, latest_patch_sha256
      FROM omnis.tenant_engineering_validation
     WHERE tenant_id = OLD.tenant_id AND job_id = OLD.job_id
     ORDER BY created_at DESC, validation_id DESC
     LIMIT 1;

    IF NOT FOUND
       OR latest_status IS DISTINCT FROM 'passed'
       OR latest_proposal_sha256 IS DISTINCT FROM OLD.proposal_sha256
       OR latest_patch_sha256 IS DISTINCT FROM expected_patch_sha256
    THEN
      RAISE EXCEPTION
        'approval requires the latest validation attempt to pass for the exact proposal and patch';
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

REVOKE ALL ON FUNCTION omnis.require_passed_validation_before_job_approval() FROM PUBLIC;
COMMENT ON FUNCTION omnis.require_passed_validation_before_job_approval() IS
  'Requires latest passed digest-bound validation evidence before human approval; rejection is never blocked.';
