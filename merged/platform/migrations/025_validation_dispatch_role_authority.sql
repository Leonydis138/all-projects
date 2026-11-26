-- Enforce the validation-result authority boundary inside PostgreSQL.
-- The scheduler may move dispatches through delivery/execution and operational
-- failure states, but only the dedicated collector may commit signed outcomes.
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

 -- This is a database-side guard, not merely an adapter convention. Role names
 -- are deliberately compared as text so migrations do not create deployment roles.
 IF current_user = 'omnis_validation_scheduler'
    AND NEW.state IN ('passed','failed','blocked') THEN
   RAISE EXCEPTION 'scheduler role cannot commit signed validation result states';
 END IF;
 IF current_user = 'omnis_validation_collector'
    AND NOT (OLD.state='running' AND NEW.state IN ('passed','failed','blocked')) THEN
   RAISE EXCEPTION 'collector role may only commit signed results from running state';
 END IF;

 IF OLD.state='prepared' AND NEW.state='publishing' AND NEW.publishing_at IS NULL THEN RAISE EXCEPTION 'publishing transition requires timestamp'; END IF;
 IF OLD.state='publishing' AND NEW.state='published' AND (NEW.published_at IS NULL OR NEW.broker_message_id IS NULL OR length(btrim(NEW.broker_message_id)) NOT BETWEEN 1 AND 200) THEN RAISE EXCEPTION 'published transition requires broker message identity'; END IF;
 IF OLD.state='published' AND NEW.state='running' AND NEW.started_at IS NULL THEN RAISE EXCEPTION 'running transition requires timestamp'; END IF;
 IF NEW.state IN ('passed','failed','blocked','cancelled','timed_out','infrastructure_error','abandoned') AND NEW.completed_at IS NULL THEN RAISE EXCEPTION 'terminal transition requires timestamp'; END IF;
 RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION omnis.enforce_tenant_validation_dispatch_transition() FROM PUBLIC;
COMMENT ON FUNCTION omnis.enforce_tenant_validation_dispatch_transition() IS
 'Enforces immutable dispatch transitions and role-specific scheduler/collector authority for signed result states.';
