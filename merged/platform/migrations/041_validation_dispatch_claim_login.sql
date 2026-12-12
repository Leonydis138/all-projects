-- Dedicated database capability for the generic signed-manifest worker claim endpoint.
-- The worker may read a dispatch manifest and atomically transition only
-- state/started_at; it cannot prepare, publish, cancel, or complete attempts.
DO $migration$
DECLARE
    role_exists BOOLEAN;
BEGIN
    SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_dispatch_claim')
      INTO role_exists;
    IF NOT role_exists THEN
        CREATE ROLE omnis_validation_dispatch_claim NOLOGIN INHERIT
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    ELSE
        IF EXISTS (
            SELECT 1 FROM pg_roles
             WHERE rolname = 'omnis_validation_dispatch_claim'
               AND (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
        ) THEN
            RAISE EXCEPTION 'omnis_validation_dispatch_claim exists with unsafe role attributes';
        END IF;
    END IF;

    GRANT USAGE ON SCHEMA omnis TO omnis_validation_dispatch_claim;
    GRANT SELECT ON omnis.tenant_validation_dispatch TO omnis_validation_dispatch_claim;
    GRANT UPDATE (state, started_at) ON omnis.tenant_validation_dispatch TO omnis_validation_dispatch_claim;
    GRANT EXECUTE ON FUNCTION omnis.consume_validation_worker_credential(UUID, TIMESTAMPTZ)
        TO omnis_validation_dispatch_claim;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_dispatch_claim_login') THEN
        RAISE EXCEPTION
            'omnis_validation_dispatch_claim_login already exists; audit memberships, ownership, and ACLs before applying migration 041';
    END IF;

    CREATE ROLE omnis_validation_dispatch_claim_login LOGIN INHERIT
        NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
        CONNECTION LIMIT 10;
    GRANT omnis_validation_dispatch_claim TO omnis_validation_dispatch_claim_login;
END;
$migration$;

COMMENT ON ROLE omnis_validation_dispatch_claim IS
    'NOLOGIN capability limited to reading dispatch manifests, transitioning published attempts to running, and consuming one-time worker credentials.';
COMMENT ON ROLE omnis_validation_dispatch_claim_login IS
    'Dedicated LOGIN identity inheriting only omnis_validation_dispatch_claim; password provisioned out-of-band.';
