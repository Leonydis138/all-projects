-- Serialize validation evidence against the one-way human decision transition.
-- FOR SHARE conflicts with the UPDATE lock used when a reviewer approves/rejects
-- the parent job. The trigger therefore observes a stable proposed row through
-- the evidence insert transaction's commit.
-- FOR SHARE requires UPDATE privilege on the parent, which evidence writers must
-- not hold. SECURITY DEFINER lets the trigger take that lock on their behalf;
-- the tenant RLS read policy still applies (FORCE RLS) and reads session GUCs.
CREATE OR REPLACE FUNCTION omnis.enforce_tenant_engineering_validation_insert()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, omnis
AS $$
DECLARE
    parent_digest CHAR(64);
    parent_status TEXT;
    parent_proposal JSONB;
    parent_patch TEXT;
    expected_patch_digest TEXT;
    expected_report_digest TEXT;
BEGIN
    SELECT proposal_sha256, status, proposal
      INTO parent_digest, parent_status, parent_proposal
      FROM omnis.tenant_engineering_job
     WHERE tenant_id = NEW.tenant_id AND job_id = NEW.job_id
     FOR SHARE;

    IF parent_digest IS NULL
       OR parent_digest IS DISTINCT FROM NEW.proposal_sha256
       OR parent_status <> 'proposed'
    THEN
        RAISE EXCEPTION 'validation evidence must bind to the current proposed job digest';
    END IF;

    IF jsonb_typeof(parent_proposal -> 'patch') <> 'string' THEN
        RAISE EXCEPTION 'engineering proposal patch must be a JSON string';
    END IF;
    parent_patch := parent_proposal ->> 'patch';
    expected_patch_digest := encode(
        public.digest(convert_to(parent_patch, 'UTF8'), 'sha256'), 'hex'
    );
    IF NEW.patch_sha256 IS DISTINCT FROM expected_patch_digest THEN
        RAISE EXCEPTION 'validation evidence patch digest does not match the proposed patch';
    END IF;

    -- Hash PostgreSQL's canonical JSONB text representation so the value
    -- persisted in this row can be checked without trusting client encoding.
    expected_report_digest := encode(
        public.digest(convert_to(NEW.report::text, 'UTF8'), 'sha256'), 'hex'
    );
    IF NEW.report_sha256 IS DISTINCT FROM expected_report_digest THEN
        RAISE EXCEPTION 'validation evidence report digest does not match the stored report';
    END IF;
    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION omnis.enforce_tenant_engineering_validation_insert() FROM PUBLIC;
