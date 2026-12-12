-- Dedicated database capability for the generic signed-manifest worker claim endpoint.
-- The worker may read a dispatch manifest and atomically transition only
-- state/started_at; it cannot prepare, publish, cancel, or complete attempts.
-- Passwords are deliberately provisioned out-of-band after this migration.
DO $migration$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname IN (
        'omnis_validation_dispatch_claim',
        'omnis_validation_dispatch_claim_login'
    )) THEN
        RAISE EXCEPTION
            'a migration 041 role name already exists; audit memberships, ownership, and ACLs before applying this migration';
    END IF;

    EXECUTE
        'CREATE ROLE omnis_validation_dispatch_claim NOLOGIN INHERIT '
        'NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS';

    EXECUTE
        'CREATE ROLE omnis_validation_dispatch_claim_login LOGIN INHERIT '
        'NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS '
        'CONNECTION LIMIT 10';

    EXECUTE 'GRANT USAGE ON SCHEMA omnis TO omnis_validation_dispatch_claim';
    EXECUTE 'GRANT SELECT ON omnis.tenant, omnis.principal, omnis.tenant_membership TO omnis_validation_dispatch_claim';
    EXECUTE 'GRANT SELECT ON omnis.tenant_validation_dispatch TO omnis_validation_dispatch_claim';
    EXECUTE 'GRANT UPDATE (state, started_at) ON omnis.tenant_validation_dispatch TO omnis_validation_dispatch_claim';
    EXECUTE 'GRANT EXECUTE ON FUNCTION omnis.consume_validation_worker_credential(UUID, TIMESTAMPTZ) TO omnis_validation_dispatch_claim';
    EXECUTE 'GRANT omnis_validation_dispatch_claim TO omnis_validation_dispatch_claim_login';
END;
$migration$;

COMMENT ON ROLE omnis_validation_dispatch_claim IS
    'NOLOGIN capability limited to reading dispatch manifests, transitioning published attempts to running, and consuming one-time worker credentials.';
COMMENT ON ROLE omnis_validation_dispatch_claim_login IS
    'Dedicated LOGIN identity inheriting only omnis_validation_dispatch_claim; password provisioned out-of-band.';
