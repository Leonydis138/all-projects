-- Durable, tenant-scoped validation evidence.
-- pgcrypto supplies database-side SHA-256 checks for the patch and report.
CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA omnis;

-- This migration creates storage only: no API route or runtime grant can mint
-- validation results. A separately provisioned worker role is required.
CREATE TABLE IF NOT EXISTS omnis.tenant_engineering_validation (
    validation_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    job_id UUID NOT NULL,
    proposal_sha256 CHAR(64) NOT NULL CHECK (proposal_sha256 ~ '^[0-9a-f]{64}$'),
    patch_sha256 CHAR(64) NOT NULL CHECK (patch_sha256 ~ '^[0-9a-f]{64}$'),
    status TEXT NOT NULL CHECK (status IN ('passed', 'failed', 'blocked')),
    runner_id TEXT NOT NULL CHECK (runner_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'),
    runner_version TEXT NOT NULL CHECK (length(btrim(runner_version)) BETWEEN 1 AND 80),
    actor_id UUID NOT NULL REFERENCES omnis.principal(principal_id) ON DELETE RESTRICT,
    started_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ NOT NULL,
    report JSONB NOT NULL CHECK (jsonb_typeof(report) = 'object'),
    report_sha256 CHAR(64) NOT NULL CHECK (report_sha256 ~ '^[0-9a-f]{64}$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT tenant_engineering_validation_time_ck CHECK (completed_at >= started_at),
    CONSTRAINT tenant_engineering_validation_report_size_ck CHECK (octet_length(report::text) <= 262144),
    CONSTRAINT tenant_engineering_validation_job_fk
      FOREIGN KEY (tenant_id, job_id)
      REFERENCES omnis.tenant_engineering_job(tenant_id, job_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS tenant_engineering_validation_job_recent_idx
    ON omnis.tenant_engineering_validation (tenant_id, job_id, created_at DESC);

ALTER TABLE omnis.tenant_engineering_validation ENABLE ROW LEVEL SECURITY;
ALTER TABLE omnis.tenant_engineering_validation FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_engineering_validation_read ON omnis.tenant_engineering_validation;
CREATE POLICY tenant_engineering_validation_read
 ON omnis.tenant_engineering_validation FOR SELECT
 USING (
   tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
   AND EXISTS (
     SELECT 1 FROM omnis.tenant_membership m
     JOIN omnis.principal p ON p.principal_id = m.principal_id
     JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
     WHERE m.tenant_id = tenant_engineering_validation.tenant_id
       AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
       AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
   )
 );

-- A worker identity must be an active member of the tenant. Table INSERT
-- privileges are intentionally NOT granted here; deployment must grant them
-- only to a dedicated worker database role, never the public API role.
DROP POLICY IF EXISTS tenant_engineering_validation_insert ON omnis.tenant_engineering_validation;
CREATE POLICY tenant_engineering_validation_insert
 ON omnis.tenant_engineering_validation FOR INSERT
 WITH CHECK (
   tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
   AND actor_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
   AND EXISTS (
     SELECT 1 FROM omnis.tenant_membership m
     JOIN omnis.principal p ON p.principal_id = m.principal_id
     JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
     WHERE m.tenant_id = tenant_engineering_validation.tenant_id
       AND m.principal_id = actor_id
       AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
   )
 );

CREATE OR REPLACE FUNCTION omnis.enforce_tenant_engineering_validation_insert()
RETURNS trigger
LANGUAGE plpgsql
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
        omnis.digest(convert_to(parent_patch, 'UTF8'), 'sha256'), 'hex'
    );
    IF NEW.patch_sha256 IS DISTINCT FROM expected_patch_digest THEN
        RAISE EXCEPTION 'validation evidence patch digest does not match the proposed patch';
    END IF;

    -- Hash PostgreSQL's canonical JSONB text representation so the value
    -- persisted in this row can be checked without trusting client encoding.
    expected_report_digest := encode(
        omnis.digest(convert_to(NEW.report::text, 'UTF8'), 'sha256'), 'hex'
    );
    IF NEW.report_sha256 IS DISTINCT FROM expected_report_digest THEN
        RAISE EXCEPTION 'validation evidence report digest does not match the stored report';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS tenant_engineering_validation_parent_check ON omnis.tenant_engineering_validation;
CREATE TRIGGER tenant_engineering_validation_parent_check
BEFORE INSERT ON omnis.tenant_engineering_validation
FOR EACH ROW EXECUTE FUNCTION omnis.enforce_tenant_engineering_validation_insert();

CREATE OR REPLACE FUNCTION omnis.reject_tenant_engineering_validation_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'engineering validation evidence is append-only';
END;
$$;

DROP TRIGGER IF EXISTS tenant_engineering_validation_immutable ON omnis.tenant_engineering_validation;
CREATE TRIGGER tenant_engineering_validation_immutable
BEFORE UPDATE OR DELETE ON omnis.tenant_engineering_validation
FOR EACH ROW EXECUTE FUNCTION omnis.reject_tenant_engineering_validation_mutation();

REVOKE ALL ON omnis.tenant_engineering_validation FROM PUBLIC;
REVOKE ALL ON FUNCTION omnis.enforce_tenant_engineering_validation_insert() FROM PUBLIC;
REVOKE ALL ON FUNCTION omnis.reject_tenant_engineering_validation_mutation() FROM PUBLIC;
