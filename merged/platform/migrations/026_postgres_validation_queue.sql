-- Durable PostgreSQL-backed broker queue for opaque validation dispatch envelopes.
-- Queue delivery is lease-based and at-least-once. The dispatch ledger remains
-- the authoritative single-use claim gate; consumers must claim via the
-- authenticated worker endpoint before acknowledging a delivery.
CREATE TABLE IF NOT EXISTS omnis.tenant_validation_dispatch_queue (
    queue_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    attempt_id UUID NOT NULL,
    job_id UUID NOT NULL,
    worker_id TEXT NOT NULL CHECK (worker_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'),
    manifest_sha256 CHAR(64) NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    message_json JSONB NOT NULL CHECK (
      jsonb_typeof(message_json) = 'object'
      AND message_json ?& ARRAY['schema','tenant_id','job_id','attempt_id','worker_id','manifest_sha256']
      AND (message_json - ARRAY['schema','tenant_id','job_id','attempt_id','worker_id','manifest_sha256']) = '{}'::jsonb
      AND message_json->>'schema' = 'omnis-validation-dispatch-v1'
      AND message_json->>'tenant_id' = tenant_id::text
      AND message_json->>'attempt_id' = attempt_id::text
      AND message_json->>'job_id' = job_id::text
      AND message_json->>'worker_id' = worker_id
      AND message_json->>'manifest_sha256' = manifest_sha256
    ),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    available_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    lease_owner TEXT,
    lease_token UUID,
    lease_expires_at TIMESTAMPTZ,
    delivery_count INTEGER NOT NULL DEFAULT 0 CHECK (delivery_count >= 0),
    acked_at TIMESTAMPTZ,
    FOREIGN KEY (tenant_id, attempt_id)
      REFERENCES omnis.tenant_validation_dispatch(tenant_id, attempt_id) ON DELETE RESTRICT,
    UNIQUE (tenant_id, attempt_id),
    CHECK (
      (lease_owner IS NULL AND lease_token IS NULL AND lease_expires_at IS NULL)
      OR (lease_owner IS NOT NULL AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)
    ),
    CHECK (acked_at IS NULL OR (lease_owner IS NULL AND lease_token IS NULL AND lease_expires_at IS NULL))
);
CREATE INDEX IF NOT EXISTS tenant_validation_queue_ready_idx
 ON omnis.tenant_validation_dispatch_queue(tenant_id, worker_id, available_at, created_at)
 WHERE acked_at IS NULL;
CREATE INDEX IF NOT EXISTS tenant_validation_queue_lease_idx
 ON omnis.tenant_validation_dispatch_queue(lease_expires_at)
 WHERE acked_at IS NULL AND lease_token IS NOT NULL;

ALTER TABLE omnis.tenant_validation_dispatch_queue ENABLE ROW LEVEL SECURITY;
ALTER TABLE omnis.tenant_validation_dispatch_queue FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_validation_queue_read ON omnis.tenant_validation_dispatch_queue;
DROP POLICY IF EXISTS tenant_validation_queue_insert ON omnis.tenant_validation_dispatch_queue;
DROP POLICY IF EXISTS tenant_validation_queue_update ON omnis.tenant_validation_dispatch_queue;
CREATE POLICY tenant_validation_queue_read ON omnis.tenant_validation_dispatch_queue FOR SELECT USING (
 tenant_id=nullif(current_setting('omnis.tenant_id',true),'')::uuid
 AND EXISTS (SELECT 1 FROM omnis.tenant_membership m
 JOIN omnis.principal p ON p.principal_id=m.principal_id
 JOIN omnis.tenant t ON t.tenant_id=m.tenant_id
 WHERE m.tenant_id=tenant_validation_dispatch_queue.tenant_id
 AND m.principal_id=nullif(current_setting('omnis.principal_id',true),'')::uuid
 AND m.status='active' AND p.status='active' AND t.status='active'));
CREATE POLICY tenant_validation_queue_insert ON omnis.tenant_validation_dispatch_queue FOR INSERT WITH CHECK (
 tenant_id=nullif(current_setting('omnis.tenant_id',true),'')::uuid
 AND EXISTS (SELECT 1 FROM omnis.tenant_membership m
 JOIN omnis.principal p ON p.principal_id=m.principal_id
 JOIN omnis.tenant t ON t.tenant_id=m.tenant_id
 WHERE m.tenant_id=tenant_validation_dispatch_queue.tenant_id
 AND m.principal_id=nullif(current_setting('omnis.principal_id',true),'')::uuid
 AND m.status='active' AND p.status='active' AND t.status='active'));
CREATE POLICY tenant_validation_queue_update ON omnis.tenant_validation_dispatch_queue FOR UPDATE USING (
 tenant_id=nullif(current_setting('omnis.tenant_id',true),'')::uuid
 AND EXISTS (SELECT 1 FROM omnis.tenant_membership m
 JOIN omnis.principal p ON p.principal_id=m.principal_id
 JOIN omnis.tenant t ON t.tenant_id=m.tenant_id
 WHERE m.tenant_id=tenant_validation_dispatch_queue.tenant_id
 AND m.principal_id=nullif(current_setting('omnis.principal_id',true),'')::uuid
 AND m.status='active' AND p.status='active' AND t.status='active'))
 WITH CHECK (tenant_id=nullif(current_setting('omnis.tenant_id',true),'')::uuid);

-- Bind every queued envelope to the exact durable publishing attempt.
-- The parent row lock prevents identity/state changes until the queue insert commits.
CREATE OR REPLACE FUNCTION omnis.enforce_tenant_validation_queue_insert()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  dispatch_job_id UUID;
  dispatch_worker_id TEXT;
  dispatch_manifest_sha256 CHAR(64);
  dispatch_state TEXT;
BEGIN
  SELECT job_id, worker_id, manifest_sha256, state
    INTO dispatch_job_id, dispatch_worker_id, dispatch_manifest_sha256, dispatch_state
    FROM omnis.tenant_validation_dispatch
   WHERE tenant_id = NEW.tenant_id AND attempt_id = NEW.attempt_id
   FOR SHARE;

  IF NOT FOUND
     OR dispatch_state IS DISTINCT FROM 'publishing'
     OR dispatch_job_id IS DISTINCT FROM NEW.job_id
     OR dispatch_worker_id IS DISTINCT FROM NEW.worker_id
     OR dispatch_manifest_sha256 IS DISTINCT FROM NEW.manifest_sha256
  THEN
    RAISE EXCEPTION 'validation queue envelope must match the exact publishing dispatch';
  END IF;
  RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS tenant_validation_queue_insert_guard ON omnis.tenant_validation_dispatch_queue;
CREATE TRIGGER tenant_validation_queue_insert_guard
 BEFORE INSERT ON omnis.tenant_validation_dispatch_queue
 FOR EACH ROW EXECUTE FUNCTION omnis.enforce_tenant_validation_queue_insert();
REVOKE ALL ON FUNCTION omnis.enforce_tenant_validation_queue_insert() FROM PUBLIC;

CREATE OR REPLACE FUNCTION omnis.enforce_tenant_validation_queue_immutability()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.queue_id IS DISTINCT FROM NEW.queue_id
 OR OLD.tenant_id IS DISTINCT FROM NEW.tenant_id
 OR OLD.attempt_id IS DISTINCT FROM NEW.attempt_id
 OR OLD.job_id IS DISTINCT FROM NEW.job_id
 OR OLD.worker_id IS DISTINCT FROM NEW.worker_id
 OR OLD.manifest_sha256 IS DISTINCT FROM NEW.manifest_sha256
 OR OLD.message_json IS DISTINCT FROM NEW.message_json
 OR OLD.created_at IS DISTINCT FROM NEW.created_at
 OR OLD.delivery_count > NEW.delivery_count
 OR (OLD.acked_at IS NOT NULL AND OLD.acked_at IS DISTINCT FROM NEW.acked_at)
 THEN RAISE EXCEPTION 'validation queue message identity is immutable'; END IF;
 IF OLD.acked_at IS NULL AND NEW.acked_at IS NOT NULL THEN
   IF OLD.lease_token IS NULL THEN
     RAISE EXCEPTION 'queue message acknowledgement requires an active lease';
   END IF;
   IF NOT EXISTS (
     SELECT 1 FROM omnis.tenant_validation_dispatch d
     WHERE d.tenant_id=OLD.tenant_id AND d.attempt_id=OLD.attempt_id
       AND d.state IN ('passed','failed','blocked','cancelled','timed_out',
                       'infrastructure_error','abandoned')
   ) THEN
     RAISE EXCEPTION 'queue message may be acknowledged only after terminal dispatch state';
   END IF;
 END IF;
 RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS tenant_validation_queue_immutability ON omnis.tenant_validation_dispatch_queue;
CREATE TRIGGER tenant_validation_queue_immutability
 BEFORE UPDATE ON omnis.tenant_validation_dispatch_queue
 FOR EACH ROW EXECUTE FUNCTION omnis.enforce_tenant_validation_queue_immutability();
REVOKE ALL ON omnis.tenant_validation_dispatch_queue FROM PUBLIC;
REVOKE ALL ON FUNCTION omnis.enforce_tenant_validation_queue_immutability() FROM PUBLIC;
COMMENT ON TABLE omnis.tenant_validation_dispatch_queue IS
 'Tenant-isolated at-least-once queue of opaque dispatch metadata. The dispatch ledger remains the authoritative single-use worker claim gate.';
