-- Durable, single-use validation dispatch ledger.
-- A publishing attempt is never automatically re-queued: after an uncertain
-- broker outcome it must be abandoned and replaced with a fresh attempt/nonce.
CREATE TABLE IF NOT EXISTS omnis.tenant_validation_dispatch (
    dispatch_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    job_id UUID NOT NULL,
    attempt_id UUID NOT NULL,
    worker_id TEXT NOT NULL CHECK (worker_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'),
    manifest_sha256 CHAR(64) NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    signed_manifest JSONB NOT NULL CHECK (jsonb_typeof(signed_manifest) = 'object'),
    state TEXT NOT NULL DEFAULT 'prepared'
      CHECK (state IN ('prepared','publishing','published','running','passed','failed','blocked','cancelled','timed_out','infrastructure_error','abandoned')),
    broker_message_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    publishing_at TIMESTAMPTZ,
    published_at TIMESTAMPTZ,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    failure_code TEXT,
    FOREIGN KEY (tenant_id, job_id)
      REFERENCES omnis.tenant_engineering_job(tenant_id, job_id) ON DELETE RESTRICT,
    UNIQUE (tenant_id, attempt_id),
    CHECK (
      (state='prepared' AND publishing_at IS NULL AND published_at IS NULL AND started_at IS NULL AND completed_at IS NULL)
      OR (state='publishing' AND publishing_at IS NOT NULL AND published_at IS NULL AND started_at IS NULL AND completed_at IS NULL)
      OR (state='published' AND publishing_at IS NOT NULL AND published_at IS NOT NULL AND started_at IS NULL AND completed_at IS NULL)
      OR (state='running' AND publishing_at IS NOT NULL AND published_at IS NOT NULL AND started_at IS NOT NULL AND completed_at IS NULL)
      OR (state IN ('passed','failed','blocked','cancelled','timed_out','infrastructure_error') AND publishing_at IS NOT NULL AND published_at IS NOT NULL AND started_at IS NOT NULL AND completed_at IS NOT NULL)
      OR (state='abandoned' AND completed_at IS NOT NULL)
    )
);
CREATE INDEX IF NOT EXISTS tenant_validation_dispatch_pending_idx
 ON omnis.tenant_validation_dispatch(created_at, dispatch_id) WHERE state='prepared';
CREATE INDEX IF NOT EXISTS tenant_validation_dispatch_job_idx
 ON omnis.tenant_validation_dispatch(tenant_id, job_id, created_at DESC);

ALTER TABLE omnis.tenant_validation_dispatch ENABLE ROW LEVEL SECURITY;
ALTER TABLE omnis.tenant_validation_dispatch FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_validation_dispatch_read ON omnis.tenant_validation_dispatch;
DROP POLICY IF EXISTS tenant_validation_dispatch_insert ON omnis.tenant_validation_dispatch;
DROP POLICY IF EXISTS tenant_validation_dispatch_update ON omnis.tenant_validation_dispatch;
CREATE POLICY tenant_validation_dispatch_read ON omnis.tenant_validation_dispatch FOR SELECT USING (
 tenant_id=nullif(current_setting('omnis.tenant_id',true),'')::uuid
 AND EXISTS (SELECT 1 FROM omnis.tenant_membership m JOIN omnis.principal p ON p.principal_id=m.principal_id JOIN omnis.tenant t ON t.tenant_id=m.tenant_id
 WHERE m.tenant_id=tenant_validation_dispatch.tenant_id AND m.principal_id=nullif(current_setting('omnis.principal_id',true),'')::uuid AND m.status='active' AND p.status='active' AND t.status='active'));
CREATE POLICY tenant_validation_dispatch_insert ON omnis.tenant_validation_dispatch FOR INSERT WITH CHECK (
 tenant_id=nullif(current_setting('omnis.tenant_id',true),'')::uuid
 AND EXISTS (SELECT 1 FROM omnis.tenant_membership m JOIN omnis.principal p ON p.principal_id=m.principal_id JOIN omnis.tenant t ON t.tenant_id=m.tenant_id
 WHERE m.tenant_id=tenant_validation_dispatch.tenant_id AND m.principal_id=nullif(current_setting('omnis.principal_id',true),'')::uuid AND m.status='active' AND p.status='active' AND t.status='active'));
CREATE POLICY tenant_validation_dispatch_update ON omnis.tenant_validation_dispatch FOR UPDATE USING (
 tenant_id=nullif(current_setting('omnis.tenant_id',true),'')::uuid
 AND EXISTS (SELECT 1 FROM omnis.tenant_membership m JOIN omnis.principal p ON p.principal_id=m.principal_id JOIN omnis.tenant t ON t.tenant_id=m.tenant_id
 WHERE m.tenant_id=tenant_validation_dispatch.tenant_id AND m.principal_id=nullif(current_setting('omnis.principal_id',true),'')::uuid AND m.status='active' AND p.status='active' AND t.status='active'))
 WITH CHECK (tenant_id=nullif(current_setting('omnis.tenant_id',true),'')::uuid);

CREATE OR REPLACE FUNCTION omnis.enforce_tenant_validation_dispatch_transition()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.dispatch_id IS DISTINCT FROM NEW.dispatch_id OR OLD.tenant_id IS DISTINCT FROM NEW.tenant_id
 OR OLD.job_id IS DISTINCT FROM NEW.job_id OR OLD.attempt_id IS DISTINCT FROM NEW.attempt_id
 OR OLD.worker_id IS DISTINCT FROM NEW.worker_id OR OLD.manifest_sha256 IS DISTINCT FROM NEW.manifest_sha256
 OR OLD.signed_manifest IS DISTINCT FROM NEW.signed_manifest OR OLD.created_at IS DISTINCT FROM NEW.created_at
 OR (OLD.publishing_at IS NOT NULL AND OLD.publishing_at IS DISTINCT FROM NEW.publishing_at)
 OR (OLD.published_at IS NOT NULL AND OLD.published_at IS DISTINCT FROM NEW.published_at)
 OR (OLD.started_at IS NOT NULL AND OLD.started_at IS DISTINCT FROM NEW.started_at)
 OR (OLD.completed_at IS NOT NULL AND OLD.completed_at IS DISTINCT FROM NEW.completed_at)
 OR (OLD.broker_message_id IS NOT NULL AND OLD.broker_message_id IS DISTINCT FROM NEW.broker_message_id)
 OR NOT ((OLD.state='prepared' AND NEW.state IN ('publishing','abandoned'))
 OR (OLD.state='publishing' AND NEW.state IN ('published','abandoned'))
 OR (OLD.state='published' AND NEW.state IN ('running','abandoned'))
 OR (OLD.state='running' AND NEW.state IN ('passed','failed','blocked','cancelled','timed_out','infrastructure_error','abandoned')))
 THEN RAISE EXCEPTION 'invalid validation dispatch transition or immutable-field mutation'; END IF;
 IF OLD.state='prepared' AND NEW.state='publishing' AND NEW.publishing_at IS NULL THEN RAISE EXCEPTION 'publishing transition requires timestamp'; END IF;
 IF OLD.state='publishing' AND NEW.state='published' AND (NEW.published_at IS NULL OR NEW.broker_message_id IS NULL OR length(btrim(NEW.broker_message_id)) NOT BETWEEN 1 AND 200) THEN RAISE EXCEPTION 'published transition requires broker message identity'; END IF;
 IF OLD.state='published' AND NEW.state='running' AND NEW.started_at IS NULL THEN RAISE EXCEPTION 'running transition requires timestamp'; END IF;
 IF NEW.state IN ('passed','failed','blocked','cancelled','timed_out','infrastructure_error','abandoned') AND NEW.completed_at IS NULL THEN RAISE EXCEPTION 'terminal transition requires timestamp'; END IF;
 RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS tenant_validation_dispatch_transition ON omnis.tenant_validation_dispatch;
CREATE TRIGGER tenant_validation_dispatch_transition BEFORE UPDATE ON omnis.tenant_validation_dispatch
 FOR EACH ROW EXECUTE FUNCTION omnis.enforce_tenant_validation_dispatch_transition();
REVOKE ALL ON omnis.tenant_validation_dispatch FROM PUBLIC;
REVOKE ALL ON FUNCTION omnis.enforce_tenant_validation_dispatch_transition() FROM PUBLIC;
COMMENT ON TABLE omnis.tenant_validation_dispatch IS
 'Tenant-scoped signed dispatch ledger. Never republish a publishing or published attempt; uncertain delivery requires abandonment and a fresh attempt/nonce.';
