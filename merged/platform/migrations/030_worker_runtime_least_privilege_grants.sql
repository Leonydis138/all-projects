-- Provision narrowly scoped SQL capabilities for separately provisioned
-- scheduler, collector, and queue-consumer roles. Roles are created and their
-- login credentials managed outside migrations; no password or login role is
-- invented here. FORCE RLS and the tenant/principal policies remain mandatory.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_scheduler') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA omnis TO omnis_validation_scheduler';
        EXECUTE 'GRANT SELECT ON omnis.tenant, omnis.principal, omnis.tenant_membership, omnis.tenant_engineering_job TO omnis_validation_scheduler';
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON omnis.tenant_validation_dispatch TO omnis_validation_scheduler';
        EXECUTE 'GRANT SELECT, INSERT ON omnis.tenant_validation_dispatch_queue TO omnis_validation_scheduler';
        EXECUTE 'GRANT UPDATE (available_at, lease_owner, lease_token, lease_expires_at, delivery_count, acked_at) ON omnis.tenant_validation_dispatch_queue TO omnis_validation_scheduler';
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_collector') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA omnis TO omnis_validation_collector';
        EXECUTE 'GRANT SELECT ON omnis.tenant, omnis.principal, omnis.tenant_membership, omnis.tenant_engineering_job TO omnis_validation_collector';
        EXECUTE 'GRANT SELECT ON omnis.tenant_validation_dispatch TO omnis_validation_collector';
        EXECUTE 'GRANT UPDATE (state, completed_at) ON omnis.tenant_validation_dispatch TO omnis_validation_collector';
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_queue_consumer') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA omnis TO omnis_validation_queue_consumer';
        EXECUTE 'GRANT SELECT ON omnis.tenant, omnis.principal, omnis.tenant_membership TO omnis_validation_queue_consumer';
        EXECUTE 'GRANT SELECT ON omnis.tenant_validation_dispatch TO omnis_validation_queue_consumer';
        EXECUTE 'GRANT SELECT ON omnis.tenant_validation_dispatch_queue TO omnis_validation_queue_consumer';
        EXECUTE 'GRANT UPDATE (available_at, lease_owner, lease_token, lease_expires_at, delivery_count, acked_at) ON omnis.tenant_validation_dispatch_queue TO omnis_validation_queue_consumer';
    END IF;
END;
$$;

COMMENT ON TABLE omnis.tenant_validation_dispatch IS
 'Tenant-scoped signed dispatch ledger. Scheduler and collector receive distinct column-scoped runtime privileges under forced RLS.';
COMMENT ON TABLE omnis.tenant_validation_dispatch_queue IS
 'Tenant-isolated at-least-once queue of opaque dispatch metadata. Scheduler and queue consumer receive bounded runtime privileges under forced RLS.';
