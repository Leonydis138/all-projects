-- Prevent dispatch creation for decided jobs or manifests bound to other work.
-- FOR SHARE on the parent job requires UPDATE privilege, which the dispatch
-- writer does not hold. SECURITY DEFINER takes the lock; the tenant RLS read
-- policy still applies (FORCE RLS) and reads the session GUCs.
CREATE OR REPLACE FUNCTION omnis.enforce_tenant_validation_dispatch_insert()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, omnis AS $$
DECLARE
  parent_status TEXT;
  parent_proposal_sha256 CHAR(64);
  parent_proposal JSONB;
  manifest_payload JSONB;
  expected_patch_sha256 TEXT;
BEGIN
  IF NEW.state <> 'prepared' THEN
    RAISE EXCEPTION 'validation dispatch must be created in prepared state';
  END IF;
  manifest_payload := NEW.signed_manifest -> 'payload';
  IF jsonb_typeof(manifest_payload) IS DISTINCT FROM 'object'
     OR manifest_payload ->> 'schema' IS DISTINCT FROM 'omnis-validation-manifest-v1'
     OR manifest_payload ->> 'tenant_id' IS DISTINCT FROM NEW.tenant_id::text
     OR manifest_payload ->> 'job_id' IS DISTINCT FROM NEW.job_id::text
     OR manifest_payload ->> 'attempt_id' IS DISTINCT FROM NEW.attempt_id::text
     OR manifest_payload ->> 'audience' IS DISTINCT FROM NEW.worker_id
  THEN
    RAISE EXCEPTION 'signed manifest identity does not match validation dispatch';
  END IF;

  SELECT status, proposal_sha256, proposal
    INTO parent_status, parent_proposal_sha256, parent_proposal
    FROM omnis.tenant_engineering_job
   WHERE tenant_id=NEW.tenant_id AND job_id=NEW.job_id
   FOR SHARE;
  IF parent_status IS DISTINCT FROM 'proposed'
     OR parent_proposal_sha256 IS DISTINCT FROM (manifest_payload ->> 'proposal_sha256')
  THEN
    RAISE EXCEPTION 'validation dispatch requires the current proposed job digest';
  END IF;
  IF jsonb_typeof(parent_proposal -> 'patch') <> 'string' THEN
    RAISE EXCEPTION 'engineering proposal patch must be a JSON string';
  END IF;
  expected_patch_sha256 := encode(
    public.digest(convert_to(parent_proposal ->> 'patch', 'UTF8'), 'sha256'), 'hex'
  );
  IF manifest_payload ->> 'patch_sha256' IS DISTINCT FROM expected_patch_sha256 THEN
    RAISE EXCEPTION 'validation dispatch patch digest does not match the proposed patch';
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS tenant_validation_dispatch_insert_guard ON omnis.tenant_validation_dispatch;
CREATE TRIGGER tenant_validation_dispatch_insert_guard
BEFORE INSERT ON omnis.tenant_validation_dispatch
FOR EACH ROW EXECUTE FUNCTION omnis.enforce_tenant_validation_dispatch_insert();

REVOKE ALL ON FUNCTION omnis.enforce_tenant_validation_dispatch_insert() FROM PUBLIC;
