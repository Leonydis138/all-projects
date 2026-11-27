-- Permit the queue consumer to acknowledge terminal queue rows that have
-- no lease, such as a message inserted immediately before a scheduler crash.
-- An unleased message is still immutable and may be acknowledged only after
-- its authoritative dispatch ledger row is terminal.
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

 IF OLD.acked_at IS NULL AND NEW.acked_at IS NOT NULL
    AND OLD.lease_token IS NULL
    AND NOT EXISTS (
      SELECT 1
        FROM omnis.tenant_validation_dispatch d
       WHERE d.tenant_id=OLD.tenant_id
         AND d.attempt_id=OLD.attempt_id
         AND d.state IN ('passed','failed','blocked','cancelled','timed_out',
                         'infrastructure_error','abandoned')
    )
 THEN
   RAISE EXCEPTION 'unleased queue message can be acknowledged only after terminal dispatch';
 END IF;
 RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION omnis.enforce_tenant_validation_queue_immutability() FROM PUBLIC;
COMMENT ON FUNCTION omnis.enforce_tenant_validation_queue_immutability() IS
 'Preserves opaque queue identity and permits unleased acknowledgement only after the authoritative dispatch becomes terminal.';
