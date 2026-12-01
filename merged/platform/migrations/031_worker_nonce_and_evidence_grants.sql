-- Complete the database capability set required by the durable nonce issuer
-- and the signed result collector. Roles remain separately provisioned,
-- non-owner, and credential-managed outside migrations.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_scheduler') THEN
        EXECUTE 'GRANT SELECT, INSERT ON omnis.tenant_validation_nonce TO omnis_validation_scheduler';
        EXECUTE 'GRANT UPDATE (consumed_at) ON omnis.tenant_validation_nonce TO omnis_validation_scheduler';
        EXECUTE 'GRANT EXECUTE ON FUNCTION omnis.consume_tenant_validation_nonce(UUID, UUID, TEXT, TEXT) TO omnis_validation_scheduler';
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_collector') THEN
        EXECUTE 'GRANT SELECT, INSERT ON omnis.tenant_engineering_validation TO omnis_validation_collector';
        EXECUTE 'GRANT SELECT, INSERT ON omnis.audit_event TO omnis_validation_collector';
        EXECUTE 'GRANT USAGE, SELECT ON SEQUENCE omnis.audit_event_sequence_seq TO omnis_validation_collector';
    END IF;
END;
$$;

COMMENT ON TABLE omnis.tenant_validation_nonce IS
 'Tenant-scoped one-time nonce registry. Only the scheduler receives read/insert and consumed_at update capability under forced RLS.';
COMMENT ON TABLE omnis.tenant_engineering_validation IS
 'Append-only signed worker validation evidence. Only the result collector receives read/insert capability under forced RLS.';
