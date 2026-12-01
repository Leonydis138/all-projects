-- Grant the non-owner runtime role the narrow DML needed by the
-- authenticated scheduler, worker claim, and queue adapters.
--
-- Both tables retain FORCE ROW LEVEL SECURITY and tenant/principal-scoped
-- policies. The role receives no DELETE, TRUNCATE, REFERENCES, TRIGGER, or
-- ownership privileges. The SECURITY DEFINER migration-owner boundary remains
-- unchanged; this migration only grants ordinary row operations.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_app') THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE '
             || 'omnis.tenant_validation_dispatch, '
             || 'omnis.tenant_validation_dispatch_queue TO omnis_app';
    END IF;
END;
$$;

COMMENT ON TABLE omnis.tenant_validation_dispatch IS
 'Tenant-scoped signed dispatch ledger. Runtime access is limited to SELECT, INSERT, UPDATE under forced RLS; never republish an uncertain attempt.';
COMMENT ON TABLE omnis.tenant_validation_dispatch_queue IS
 'Tenant-isolated at-least-once queue of opaque dispatch metadata. Runtime access is limited to SELECT, INSERT, UPDATE under forced RLS.';
