-- Dedicated LOGIN identities for the pre-existing least-privilege capability groups.
-- Passwords are deliberately provisioned out-of-band after this migration.
-- Each login inherits exactly one capability group and receives no direct
-- table grants, owner privileges, BYPASSRLS, or role-management attributes.
DO $migration$
DECLARE
    item RECORD;
    unsafe_role BOOLEAN;
BEGIN
    FOR item IN
        SELECT *
          FROM (VALUES
            ('omnis_validation_scheduler_login', 'omnis_validation_scheduler'),
            ('omnis_validation_queue_consumer_login', 'omnis_validation_queue_consumer'),
            ('omnis_validation_collector_login', 'omnis_validation_collector'),
            ('omnis_validation_artifact_service_login', 'omnis_validation_artifact_service'),
            ('omnis_validation_worker_claim_login', 'omnis_validation_worker_claim')
          ) AS roles(login_role, capability_role)
    LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = item.capability_role) THEN
            RAISE EXCEPTION 'required capability group % is missing', item.capability_role;
        END IF;

        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = item.login_role) THEN
            EXECUTE format(
                'CREATE ROLE %I LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 10',
                item.login_role
            );
        ELSE
            SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
              INTO unsafe_role
              FROM pg_roles
             WHERE rolname = item.login_role;
            IF unsafe_role IS DISTINCT FROM FALSE THEN
                RAISE EXCEPTION 'login role % exists with unsafe elevated attributes', item.login_role;
            END IF;
            EXECUTE format(
                'ALTER ROLE %I LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 10',
                item.login_role
            );
        END IF;

        EXECUTE format('GRANT %I TO %I', item.capability_role, item.login_role);
    END LOOP;
END;
$migration$;

COMMENT ON ROLE omnis_validation_scheduler_login IS
    'Dedicated LOGIN identity inheriting only omnis_validation_scheduler capability; password provisioned out-of-band.';
COMMENT ON ROLE omnis_validation_queue_consumer_login IS
    'Dedicated LOGIN identity inheriting only omnis_validation_queue_consumer capability; password provisioned out-of-band.';
COMMENT ON ROLE omnis_validation_collector_login IS
    'Dedicated LOGIN identity inheriting only omnis_validation_collector capability; password provisioned out-of-band.';
COMMENT ON ROLE omnis_validation_artifact_service_login IS
    'Dedicated LOGIN identity inheriting only omnis_validation_artifact_service capability; password provisioned out-of-band.';
COMMENT ON ROLE omnis_validation_worker_claim_login IS
    'Dedicated LOGIN identity inheriting only omnis_validation_worker_claim capability; password provisioned out-of-band.';
