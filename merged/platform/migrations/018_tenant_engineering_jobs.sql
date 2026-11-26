-- Tenant-isolated engineering proposals and explicit human decisions.
-- This ledger deliberately has no execution state or execution credentials.
CREATE TABLE IF NOT EXISTS omnis.tenant_engineering_job (
    job_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES omnis.tenant(tenant_id) ON DELETE RESTRICT,
    status TEXT NOT NULL DEFAULT 'proposed'
        CHECK (status IN ('proposed', 'approved', 'rejected')),
    proposal JSONB NOT NULL CHECK (jsonb_typeof(proposal) = 'object'),
    proposal_sha256 CHAR(64) NOT NULL CHECK (proposal_sha256 ~ '^[0-9a-f]{64}$'),
    created_by UUID NOT NULL REFERENCES omnis.principal(principal_id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_by UUID REFERENCES omnis.principal(principal_id) ON DELETE RESTRICT,
    decided_at TIMESTAMPTZ,
    decision_note TEXT,
    CONSTRAINT tenant_engineering_job_decision_ck CHECK (
        (status = 'proposed' AND decided_by IS NULL AND decided_at IS NULL AND decision_note IS NULL)
        OR
        (status IN ('approved', 'rejected') AND decided_by IS NOT NULL
         AND decided_at IS NOT NULL AND decision_note IS NOT NULL AND length(btrim(decision_note)) BETWEEN 8 AND 1000)
    ),
    CONSTRAINT tenant_engineering_job_tenant_id_uq UNIQUE (tenant_id, job_id)
);

CREATE INDEX IF NOT EXISTS tenant_engineering_job_recent_idx
    ON omnis.tenant_engineering_job (tenant_id, created_at DESC, job_id);

ALTER TABLE omnis.tenant_engineering_job ENABLE ROW LEVEL SECURITY;
ALTER TABLE omnis.tenant_engineering_job FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_engineering_job_read ON omnis.tenant_engineering_job;
DROP POLICY IF EXISTS tenant_engineering_job_insert ON omnis.tenant_engineering_job;
DROP POLICY IF EXISTS tenant_engineering_job_decide ON omnis.tenant_engineering_job;

CREATE POLICY tenant_engineering_job_read ON omnis.tenant_engineering_job
 FOR SELECT USING (
  tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
  AND EXISTS (
   SELECT 1 FROM omnis.tenant_membership m
   JOIN omnis.principal p ON p.principal_id=m.principal_id
   JOIN omnis.tenant t ON t.tenant_id=m.tenant_id
   WHERE m.tenant_id=tenant_engineering_job.tenant_id
    AND m.principal_id=nullif(current_setting('omnis.principal_id', true), '')::uuid
    AND m.status='active' AND p.status='active' AND t.status='active'));

CREATE POLICY tenant_engineering_job_insert ON omnis.tenant_engineering_job
 FOR INSERT WITH CHECK (
  tenant_id=nullif(current_setting('omnis.tenant_id', true), '')::uuid
  AND created_by=nullif(current_setting('omnis.principal_id', true), '')::uuid
  AND status='proposed' AND decided_by IS NULL AND decided_at IS NULL AND decision_note IS NULL
  AND EXISTS (
   SELECT 1 FROM omnis.tenant_membership m
   JOIN omnis.principal p ON p.principal_id=m.principal_id
   JOIN omnis.tenant t ON t.tenant_id=m.tenant_id
   WHERE m.tenant_id=tenant_engineering_job.tenant_id
    AND m.principal_id=created_by
    AND m.status='active' AND p.status='active' AND t.status='active'));

CREATE POLICY tenant_engineering_job_decide ON omnis.tenant_engineering_job
 FOR UPDATE
 USING (
  tenant_id=nullif(current_setting('omnis.tenant_id', true), '')::uuid
  AND status='proposed'
  AND EXISTS (
   SELECT 1 FROM omnis.tenant_membership m
   JOIN omnis.principal p ON p.principal_id=m.principal_id
   JOIN omnis.tenant t ON t.tenant_id=m.tenant_id
   WHERE m.tenant_id=tenant_engineering_job.tenant_id
    AND m.principal_id=nullif(current_setting('omnis.principal_id', true), '')::uuid
    AND m.status='active' AND p.status='active' AND t.status='active'))
 WITH CHECK (
  tenant_id=nullif(current_setting('omnis.tenant_id', true), '')::uuid
  AND status IN ('approved', 'rejected')
  AND decided_by=nullif(current_setting('omnis.principal_id', true), '')::uuid
  AND decided_at IS NOT NULL AND length(btrim(decision_note)) BETWEEN 8 AND 1000
  AND EXISTS (
   SELECT 1 FROM omnis.tenant_membership m
   JOIN omnis.principal p ON p.principal_id=m.principal_id
   JOIN omnis.tenant t ON t.tenant_id=m.tenant_id
   WHERE m.tenant_id=tenant_engineering_job.tenant_id
    AND m.principal_id=decided_by
    AND m.status='active' AND p.status='active' AND t.status='active'));

REVOKE ALL ON omnis.tenant_engineering_job FROM PUBLIC;


-- Proposal content and its digest are immutable. The only permitted UPDATE is
-- one terminal human decision from proposed -> approved/rejected.
CREATE OR REPLACE FUNCTION omnis.enforce_tenant_engineering_job_transition()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.tenant_id IS DISTINCT FROM NEW.tenant_id
       OR OLD.proposal IS DISTINCT FROM NEW.proposal
       OR OLD.proposal_sha256 IS DISTINCT FROM NEW.proposal_sha256
       OR OLD.created_by IS DISTINCT FROM NEW.created_by
       OR OLD.created_at IS DISTINCT FROM NEW.created_at
       OR OLD.job_id IS DISTINCT FROM NEW.job_id
       OR OLD.status <> 'proposed'
       OR NEW.status NOT IN ('approved', 'rejected')
       OR NEW.decided_by IS DISTINCT FROM nullif(current_setting('omnis.principal_id', true), '')::uuid
       OR NEW.decided_at IS NULL
       OR NEW.decision_note IS NULL
       OR length(btrim(NEW.decision_note)) NOT BETWEEN 8 AND 1000
    THEN
        RAISE EXCEPTION 'invalid engineering job transition';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS tenant_engineering_job_transition ON omnis.tenant_engineering_job;
CREATE TRIGGER tenant_engineering_job_transition
BEFORE UPDATE ON omnis.tenant_engineering_job
FOR EACH ROW EXECUTE FUNCTION omnis.enforce_tenant_engineering_job_transition();
REVOKE ALL ON FUNCTION omnis.enforce_tenant_engineering_job_transition() FROM PUBLIC;
