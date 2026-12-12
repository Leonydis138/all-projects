-- The exchange API is read-only at the table layer. Its LOGIN identity can
-- invoke only the two narrow SECURITY DEFINER lookup functions below.
DO $roles$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_circleci_exchange')
       OR EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_circleci_exchange_login') THEN
        RAISE EXCEPTION
            'CircleCI exchange role name already exists; audit its attributes, memberships, ownership, and ACLs before applying migration 042';
    END IF;

    CREATE ROLE omnis_validation_circleci_exchange NOLOGIN INHERIT
        NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    CREATE ROLE omnis_validation_circleci_exchange_login LOGIN INHERIT
        NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
        CONNECTION LIMIT 10;
    GRANT omnis_validation_circleci_exchange TO omnis_validation_circleci_exchange_login;
END;
$roles$;

-- Persist the scheduler principal on each CircleCI dispatch and resolve
-- the tenant/principal scope only from a verified, active, persisted attempt.
DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_schema = 'omnis'
           AND table_name = 'tenant_circleci_pipeline_dispatch'
           AND column_name = 'principal_id'
    ) THEN
        ALTER TABLE omnis.tenant_circleci_pipeline_dispatch
            ADD COLUMN principal_id UUID;
    END IF;

    IF EXISTS (
        SELECT 1 FROM omnis.tenant_circleci_pipeline_dispatch
         WHERE principal_id IS NULL
    ) THEN
        RAISE EXCEPTION
            'migration 042 requires every existing CircleCI dispatch to be reconciled with its scheduler principal before applying';
    END IF;

    ALTER TABLE omnis.tenant_circleci_pipeline_dispatch
        ALTER COLUMN principal_id SET NOT NULL;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'tenant_circleci_pipeline_dispatch_principal_fk'
           AND conrelid = 'omnis.tenant_circleci_pipeline_dispatch'::regclass
    ) THEN
        ALTER TABLE omnis.tenant_circleci_pipeline_dispatch
            ADD CONSTRAINT tenant_circleci_pipeline_dispatch_principal_fk
            FOREIGN KEY (principal_id)
            REFERENCES omnis.principal(principal_id)
            ON DELETE RESTRICT;
    END IF;
END;
$migration$;

ALTER TABLE omnis.tenant_circleci_pipeline_dispatch
    DROP CONSTRAINT IF EXISTS tenant_circleci_pipeline_dispatch_checkout_source_check,
    DROP CONSTRAINT IF EXISTS tenant_circleci_pipeline_dispatch_config_source_check;

ALTER TABLE omnis.tenant_circleci_pipeline_dispatch
    ADD CONSTRAINT tenant_circleci_pipeline_dispatch_checkout_source_check
        CHECK (checkout_source ~ '^(github\.com|bitbucket\.org)/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+
    ON omnis.tenant_circleci_pipeline_dispatch (attempt_id);

-- The scheduler can see only dispatches created by its current principal.
DROP POLICY IF EXISTS tenant_circleci_pipeline_dispatch_read
    ON omnis.tenant_circleci_pipeline_dispatch;
CREATE POLICY tenant_circleci_pipeline_dispatch_read
ON omnis.tenant_circleci_pipeline_dispatch FOR SELECT USING (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
    AND EXISTS (
        SELECT 1
        FROM omnis.tenant_membership m
        JOIN omnis.principal p ON p.principal_id = m.principal_id
        JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
        WHERE m.tenant_id = tenant_circleci_pipeline_dispatch.tenant_id
          AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
          AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    )
);

DROP POLICY IF EXISTS tenant_circleci_pipeline_dispatch_insert
    ON omnis.tenant_circleci_pipeline_dispatch;
CREATE POLICY tenant_circleci_pipeline_dispatch_insert
ON omnis.tenant_circleci_pipeline_dispatch FOR INSERT WITH CHECK (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
    AND state = 'prepared'
    AND EXISTS (
        SELECT 1
        FROM omnis.tenant_membership m
        JOIN omnis.principal p ON p.principal_id = m.principal_id
        JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
        WHERE m.tenant_id = tenant_circleci_pipeline_dispatch.tenant_id
          AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
          AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    )
);

DROP POLICY IF EXISTS tenant_circleci_pipeline_dispatch_update
    ON omnis.tenant_circleci_pipeline_dispatch;
CREATE POLICY tenant_circleci_pipeline_dispatch_update
ON omnis.tenant_circleci_pipeline_dispatch FOR UPDATE
USING (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
    AND EXISTS (
        SELECT 1
        FROM omnis.tenant_membership m
        JOIN omnis.principal p ON p.principal_id = m.principal_id
        JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
        WHERE m.tenant_id = tenant_circleci_pipeline_dispatch.tenant_id
          AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
          AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    )
)
WITH CHECK (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
);

CREATE OR REPLACE FUNCTION omnis.enforce_circleci_pipeline_dispatch_transition()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.dispatch_id IS DISTINCT FROM NEW.dispatch_id
      OR OLD.tenant_id IS DISTINCT FROM NEW.tenant_id
      OR OLD.principal_id IS DISTINCT FROM NEW.principal_id
      OR OLD.attempt_id IS DISTINCT FROM NEW.attempt_id
      OR OLD.circleci_project_id IS DISTINCT FROM NEW.circleci_project_id
      OR OLD.circleci_project_slug IS DISTINCT FROM NEW.circleci_project_slug
      OR OLD.pipeline_definition_id IS DISTINCT FROM NEW.pipeline_definition_id
      OR OLD.checkout_source IS DISTINCT FROM NEW.checkout_source
      OR OLD.checkout_ref IS DISTINCT FROM NEW.checkout_ref
      OR OLD.config_source IS DISTINCT FROM NEW.config_source
      OR OLD.config_ref IS DISTINCT FROM NEW.config_ref
      OR OLD.snapshot_sha256 IS DISTINCT FROM NEW.snapshot_sha256
      OR OLD.patch_sha256 IS DISTINCT FROM NEW.patch_sha256
      OR OLD.request_fingerprint IS DISTINCT FROM NEW.request_fingerprint
      OR OLD.created_at IS DISTINCT FROM NEW.created_at
      OR (OLD.triggering_at IS NOT NULL AND OLD.triggering_at IS DISTINCT FROM NEW.triggering_at)
      OR (OLD.triggered_at IS NOT NULL AND OLD.triggered_at IS DISTINCT FROM NEW.triggered_at)
      OR (OLD.circleci_pipeline_id IS NOT NULL AND OLD.circleci_pipeline_id IS DISTINCT FROM NEW.circleci_pipeline_id)
      OR NOT (
        (OLD.state = 'prepared' AND NEW.state = 'triggering')
        OR (OLD.state = 'triggering' AND NEW.state IN ('triggered','rejected','uncertain'))
        OR (OLD.state = 'uncertain' AND NEW.state = 'triggered')
      )
    THEN
        RAISE EXCEPTION 'invalid CircleCI pipeline dispatch transition or immutable-field mutation';
    END IF;

    IF OLD.state = 'prepared' AND NEW.state = 'triggering'
      AND (NEW.triggering_at IS NULL OR NEW.failure_code IS NOT NULL
        OR NEW.triggered_at IS NOT NULL OR NEW.circleci_pipeline_id IS NOT NULL)
    THEN
        RAISE EXCEPTION 'triggering transition requires only its reservation timestamp';
    END IF;

    IF OLD.state = 'triggering' AND NEW.state = 'triggered'
      AND (NEW.triggered_at IS NULL OR NEW.circleci_pipeline_id IS NULL OR NEW.failure_code IS NOT NULL)
    THEN
        RAISE EXCEPTION 'triggered transition requires pipeline UUID and acknowledgement timestamp';
    END IF;

    IF OLD.state = 'triggering' AND NEW.state IN ('rejected','uncertain')
      AND (NEW.failure_code IS NULL OR NEW.triggered_at IS NOT NULL OR NEW.circleci_pipeline_id IS NOT NULL)
    THEN
        RAISE EXCEPTION 'rejected or uncertain transition requires a normalized failure code only';
    END IF;

    IF OLD.state = 'uncertain' AND NEW.state = 'triggered'
      AND (NEW.circleci_pipeline_id IS NULL OR NEW.triggered_at IS NULL OR NEW.failure_code IS NOT NULL)
    THEN
        RAISE EXCEPTION 'uncertain reconciliation requires a unique pipeline UUID and acknowledgement timestamp';
    END IF;

    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION omnis.resolve_circleci_exchange_scope(
    p_attempt_id UUID,
    p_project_id UUID,
    p_project_slug TEXT,
    p_pipeline_definition_id UUID,
    p_worker_id TEXT
)
RETURNS TABLE (tenant_id UUID, principal_id UUID)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, omnis
SET row_security = off
AS $function$
    SELECT dispatch.tenant_id, dispatch.principal_id
      FROM omnis.tenant_circleci_pipeline_dispatch AS dispatch
      JOIN omnis.tenant_validation_dispatch AS parent
        ON parent.tenant_id = dispatch.tenant_id
       AND parent.attempt_id = dispatch.attempt_id
      JOIN omnis.tenant_membership AS membership
        ON membership.tenant_id = dispatch.tenant_id
       AND membership.principal_id = dispatch.principal_id
      JOIN omnis.principal AS principal
        ON principal.principal_id = dispatch.principal_id
      JOIN omnis.tenant AS tenant
        ON tenant.tenant_id = dispatch.tenant_id
     WHERE dispatch.attempt_id = p_attempt_id
       AND dispatch.circleci_project_id = p_project_id
       AND dispatch.circleci_project_slug = p_project_slug
       AND dispatch.pipeline_definition_id = p_pipeline_definition_id
       AND dispatch.state = 'triggered'
       AND parent.worker_id = p_worker_id
       AND parent.state IN ('published', 'running')
       AND membership.status = 'active'
       AND principal.status = 'active'
       AND tenant.status = 'active'
     LIMIT 1;
$function$;

CREATE OR REPLACE FUNCTION omnis.get_circleci_attempt_authorization_record(
    p_tenant_id UUID,
    p_principal_id UUID,
    p_attempt_id UUID,
    p_project_id UUID,
    p_project_slug TEXT,
    p_pipeline_definition_id UUID,
    p_worker_id TEXT
)
RETURNS TABLE (
    tenant_id UUID,
    principal_id UUID,
    attempt_id UUID,
    circleci_project_id UUID,
    circleci_project_slug TEXT,
    state TEXT,
    circleci_pipeline_id UUID,
    worker_id TEXT,
    parent_attempt_state TEXT
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, omnis
SET row_security = off
AS $function$
    SELECT dispatch.tenant_id,
           dispatch.principal_id,
           dispatch.attempt_id,
           dispatch.circleci_project_id,
           dispatch.circleci_project_slug,
           dispatch.state,
           dispatch.circleci_pipeline_id,
           parent.worker_id,
           parent.state
      FROM omnis.tenant_circleci_pipeline_dispatch AS dispatch
      JOIN omnis.tenant_validation_dispatch AS parent
        ON parent.tenant_id = dispatch.tenant_id
       AND parent.attempt_id = dispatch.attempt_id
      JOIN omnis.tenant_membership AS membership
        ON membership.tenant_id = dispatch.tenant_id
       AND membership.principal_id = dispatch.principal_id
      JOIN omnis.principal AS principal
        ON principal.principal_id = dispatch.principal_id
      JOIN omnis.tenant AS tenant
        ON tenant.tenant_id = dispatch.tenant_id
     WHERE dispatch.tenant_id = p_tenant_id
       AND dispatch.principal_id = p_principal_id
       AND dispatch.attempt_id = p_attempt_id
       AND dispatch.circleci_project_id = p_project_id
       AND dispatch.circleci_project_slug = p_project_slug
       AND dispatch.pipeline_definition_id = p_pipeline_definition_id
       AND dispatch.state = 'triggered'
       AND parent.worker_id = p_worker_id
       AND parent.state IN ('published', 'running')
       AND membership.status = 'active'
       AND principal.status = 'active'
       AND tenant.status = 'active'
     LIMIT 1;
$function$;

REVOKE ALL ON FUNCTION omnis.resolve_circleci_exchange_scope(UUID, UUID, TEXT, UUID, TEXT)
    FROM PUBLIC;

REVOKE ALL ON FUNCTION omnis.get_circleci_attempt_authorization_record(UUID, UUID, UUID, UUID, TEXT, UUID, TEXT)
    FROM PUBLIC;

-- The exchange identity has schema access and function EXECUTE only; it has
-- no direct SELECT/INSERT/UPDATE rights on tenant tables.
GRANT USAGE ON SCHEMA omnis TO omnis_validation_circleci_exchange;
REVOKE ALL ON ALL TABLES IN SCHEMA omnis FROM omnis_validation_circleci_exchange;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA omnis FROM omnis_validation_circleci_exchange;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA omnis FROM omnis_validation_circleci_exchange;
GRANT EXECUTE ON FUNCTION omnis.resolve_circleci_exchange_scope(UUID, UUID, TEXT, UUID, TEXT)
    TO omnis_validation_circleci_exchange;
GRANT EXECUTE ON FUNCTION omnis.get_circleci_attempt_authorization_record(UUID, UUID, UUID, UUID, TEXT, UUID, TEXT)
    TO omnis_validation_circleci_exchange;

COMMENT ON ROLE omnis_validation_circleci_exchange IS
    'NOLOGIN capability restricted to the two SECURITY DEFINER CircleCI attempt scope/authorization lookup functions.';
COMMENT ON ROLE omnis_validation_circleci_exchange_login IS
    'Dedicated LOGIN identity for the CircleCI OIDC credential-exchange service; no direct tenant table privileges, password provisioned out-of-band.';
COMMENT ON FUNCTION omnis.get_circleci_attempt_authorization_record(UUID, UUID, UUID, UUID, TEXT, UUID, TEXT) IS
    'Narrow SECURITY DEFINER lookup for the active CircleCI attempt after tenant scope resolution; returns only the fields required to authorize persisted pipeline/workflow/job lineage.';


COMMENT ON COLUMN omnis.tenant_circleci_pipeline_dispatch.principal_id IS
    'Active tenant principal that prepared the CircleCI dispatch; immutable and used to resolve the exchange scope.';
COMMENT ON FUNCTION omnis.resolve_circleci_exchange_scope(UUID, UUID, TEXT, UUID, TEXT) IS
    'Narrow SECURITY DEFINER resolver: maps a verified CircleCI attempt/project/definition/worker to its active tenant principal without exposing cross-tenant dispatch data.';
),
    ADD CONSTRAINT tenant_circleci_pipeline_dispatch_config_source_check
        CHECK (config_source ~ '^(github\\.com|bitbucket\\.org)/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+
    ON omnis.tenant_circleci_pipeline_dispatch (attempt_id);

-- The scheduler can see only dispatches created by its current principal.
DROP POLICY IF EXISTS tenant_circleci_pipeline_dispatch_read
    ON omnis.tenant_circleci_pipeline_dispatch;
CREATE POLICY tenant_circleci_pipeline_dispatch_read
ON omnis.tenant_circleci_pipeline_dispatch FOR SELECT USING (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
    AND EXISTS (
        SELECT 1
        FROM omnis.tenant_membership m
        JOIN omnis.principal p ON p.principal_id = m.principal_id
        JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
        WHERE m.tenant_id = tenant_circleci_pipeline_dispatch.tenant_id
          AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
          AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    )
);

DROP POLICY IF EXISTS tenant_circleci_pipeline_dispatch_insert
    ON omnis.tenant_circleci_pipeline_dispatch;
CREATE POLICY tenant_circleci_pipeline_dispatch_insert
ON omnis.tenant_circleci_pipeline_dispatch FOR INSERT WITH CHECK (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
    AND state = 'prepared'
    AND EXISTS (
        SELECT 1
        FROM omnis.tenant_membership m
        JOIN omnis.principal p ON p.principal_id = m.principal_id
        JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
        WHERE m.tenant_id = tenant_circleci_pipeline_dispatch.tenant_id
          AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
          AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    )
);

DROP POLICY IF EXISTS tenant_circleci_pipeline_dispatch_update
    ON omnis.tenant_circleci_pipeline_dispatch;
CREATE POLICY tenant_circleci_pipeline_dispatch_update
ON omnis.tenant_circleci_pipeline_dispatch FOR UPDATE
USING (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
    AND EXISTS (
        SELECT 1
        FROM omnis.tenant_membership m
        JOIN omnis.principal p ON p.principal_id = m.principal_id
        JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
        WHERE m.tenant_id = tenant_circleci_pipeline_dispatch.tenant_id
          AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
          AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    )
)
WITH CHECK (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
);

CREATE OR REPLACE FUNCTION omnis.enforce_circleci_pipeline_dispatch_transition()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.dispatch_id IS DISTINCT FROM NEW.dispatch_id
      OR OLD.tenant_id IS DISTINCT FROM NEW.tenant_id
      OR OLD.principal_id IS DISTINCT FROM NEW.principal_id
      OR OLD.attempt_id IS DISTINCT FROM NEW.attempt_id
      OR OLD.circleci_project_id IS DISTINCT FROM NEW.circleci_project_id
      OR OLD.circleci_project_slug IS DISTINCT FROM NEW.circleci_project_slug
      OR OLD.pipeline_definition_id IS DISTINCT FROM NEW.pipeline_definition_id
      OR OLD.checkout_source IS DISTINCT FROM NEW.checkout_source
      OR OLD.checkout_ref IS DISTINCT FROM NEW.checkout_ref
      OR OLD.config_source IS DISTINCT FROM NEW.config_source
      OR OLD.config_ref IS DISTINCT FROM NEW.config_ref
      OR OLD.snapshot_sha256 IS DISTINCT FROM NEW.snapshot_sha256
      OR OLD.patch_sha256 IS DISTINCT FROM NEW.patch_sha256
      OR OLD.request_fingerprint IS DISTINCT FROM NEW.request_fingerprint
      OR OLD.created_at IS DISTINCT FROM NEW.created_at
      OR (OLD.triggering_at IS NOT NULL AND OLD.triggering_at IS DISTINCT FROM NEW.triggering_at)
      OR (OLD.triggered_at IS NOT NULL AND OLD.triggered_at IS DISTINCT FROM NEW.triggered_at)
      OR (OLD.circleci_pipeline_id IS NOT NULL AND OLD.circleci_pipeline_id IS DISTINCT FROM NEW.circleci_pipeline_id)
      OR NOT (
        (OLD.state = 'prepared' AND NEW.state = 'triggering')
        OR (OLD.state = 'triggering' AND NEW.state IN ('triggered','rejected','uncertain'))
        OR (OLD.state = 'uncertain' AND NEW.state = 'triggered')
      )
    THEN
        RAISE EXCEPTION 'invalid CircleCI pipeline dispatch transition or immutable-field mutation';
    END IF;

    IF OLD.state = 'prepared' AND NEW.state = 'triggering'
      AND (NEW.triggering_at IS NULL OR NEW.failure_code IS NOT NULL
        OR NEW.triggered_at IS NOT NULL OR NEW.circleci_pipeline_id IS NOT NULL)
    THEN
        RAISE EXCEPTION 'triggering transition requires only its reservation timestamp';
    END IF;

    IF OLD.state = 'triggering' AND NEW.state = 'triggered'
      AND (NEW.triggered_at IS NULL OR NEW.circleci_pipeline_id IS NULL OR NEW.failure_code IS NOT NULL)
    THEN
        RAISE EXCEPTION 'triggered transition requires pipeline UUID and acknowledgement timestamp';
    END IF;

    IF OLD.state = 'triggering' AND NEW.state IN ('rejected','uncertain')
      AND (NEW.failure_code IS NULL OR NEW.triggered_at IS NOT NULL OR NEW.circleci_pipeline_id IS NOT NULL)
    THEN
        RAISE EXCEPTION 'rejected or uncertain transition requires a normalized failure code only';
    END IF;

    IF OLD.state = 'uncertain' AND NEW.state = 'triggered'
      AND (NEW.circleci_pipeline_id IS NULL OR NEW.triggered_at IS NULL OR NEW.failure_code IS NOT NULL)
    THEN
        RAISE EXCEPTION 'uncertain reconciliation requires a unique pipeline UUID and acknowledgement timestamp';
    END IF;

    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION omnis.resolve_circleci_exchange_scope(
    p_attempt_id UUID,
    p_project_id UUID,
    p_project_slug TEXT,
    p_pipeline_definition_id UUID,
    p_worker_id TEXT
)
RETURNS TABLE (tenant_id UUID, principal_id UUID)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, omnis
SET row_security = off
AS $function$
    SELECT dispatch.tenant_id, dispatch.principal_id
      FROM omnis.tenant_circleci_pipeline_dispatch AS dispatch
      JOIN omnis.tenant_validation_dispatch AS parent
        ON parent.tenant_id = dispatch.tenant_id
       AND parent.attempt_id = dispatch.attempt_id
      JOIN omnis.tenant_membership AS membership
        ON membership.tenant_id = dispatch.tenant_id
       AND membership.principal_id = dispatch.principal_id
      JOIN omnis.principal AS principal
        ON principal.principal_id = dispatch.principal_id
      JOIN omnis.tenant AS tenant
        ON tenant.tenant_id = dispatch.tenant_id
     WHERE dispatch.attempt_id = p_attempt_id
       AND dispatch.circleci_project_id = p_project_id
       AND dispatch.circleci_project_slug = p_project_slug
       AND dispatch.pipeline_definition_id = p_pipeline_definition_id
       AND dispatch.state = 'triggered'
       AND parent.worker_id = p_worker_id
       AND parent.state IN ('published', 'running')
       AND membership.status = 'active'
       AND principal.status = 'active'
       AND tenant.status = 'active'
     LIMIT 1;
$function$;

REVOKE ALL ON FUNCTION omnis.resolve_circleci_exchange_scope(UUID, UUID, TEXT, UUID, TEXT)
    FROM PUBLIC;

DO $grants$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_scheduler') THEN
        GRANT EXECUTE ON FUNCTION omnis.resolve_circleci_exchange_scope(UUID, UUID, TEXT, UUID, TEXT)
            TO omnis_validation_scheduler;
    END IF;
END;
$grants$;

COMMENT ON COLUMN omnis.tenant_circleci_pipeline_dispatch.principal_id IS
    'Active tenant principal that prepared the CircleCI dispatch; immutable and used to resolve the exchange scope.';
COMMENT ON FUNCTION omnis.resolve_circleci_exchange_scope(UUID, UUID, TEXT, UUID, TEXT) IS
    'Narrow SECURITY DEFINER resolver: maps a verified CircleCI attempt/project/definition/worker to its active tenant principal without exposing cross-tenant dispatch data.';
);

CREATE UNIQUE INDEX IF NOT EXISTS tenant_circleci_pipeline_dispatch_attempt_uidx
    ON omnis.tenant_circleci_pipeline_dispatch (attempt_id);

-- The scheduler can see only dispatches created by its current principal.
DROP POLICY IF EXISTS tenant_circleci_pipeline_dispatch_read
    ON omnis.tenant_circleci_pipeline_dispatch;
CREATE POLICY tenant_circleci_pipeline_dispatch_read
ON omnis.tenant_circleci_pipeline_dispatch FOR SELECT USING (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
    AND EXISTS (
        SELECT 1
        FROM omnis.tenant_membership m
        JOIN omnis.principal p ON p.principal_id = m.principal_id
        JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
        WHERE m.tenant_id = tenant_circleci_pipeline_dispatch.tenant_id
          AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
          AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    )
);

DROP POLICY IF EXISTS tenant_circleci_pipeline_dispatch_insert
    ON omnis.tenant_circleci_pipeline_dispatch;
CREATE POLICY tenant_circleci_pipeline_dispatch_insert
ON omnis.tenant_circleci_pipeline_dispatch FOR INSERT WITH CHECK (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
    AND state = 'prepared'
    AND EXISTS (
        SELECT 1
        FROM omnis.tenant_membership m
        JOIN omnis.principal p ON p.principal_id = m.principal_id
        JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
        WHERE m.tenant_id = tenant_circleci_pipeline_dispatch.tenant_id
          AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
          AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    )
);

DROP POLICY IF EXISTS tenant_circleci_pipeline_dispatch_update
    ON omnis.tenant_circleci_pipeline_dispatch;
CREATE POLICY tenant_circleci_pipeline_dispatch_update
ON omnis.tenant_circleci_pipeline_dispatch FOR UPDATE
USING (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
    AND EXISTS (
        SELECT 1
        FROM omnis.tenant_membership m
        JOIN omnis.principal p ON p.principal_id = m.principal_id
        JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
        WHERE m.tenant_id = tenant_circleci_pipeline_dispatch.tenant_id
          AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
          AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    )
)
WITH CHECK (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
);

CREATE OR REPLACE FUNCTION omnis.enforce_circleci_pipeline_dispatch_transition()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.dispatch_id IS DISTINCT FROM NEW.dispatch_id
      OR OLD.tenant_id IS DISTINCT FROM NEW.tenant_id
      OR OLD.principal_id IS DISTINCT FROM NEW.principal_id
      OR OLD.attempt_id IS DISTINCT FROM NEW.attempt_id
      OR OLD.circleci_project_id IS DISTINCT FROM NEW.circleci_project_id
      OR OLD.circleci_project_slug IS DISTINCT FROM NEW.circleci_project_slug
      OR OLD.pipeline_definition_id IS DISTINCT FROM NEW.pipeline_definition_id
      OR OLD.checkout_source IS DISTINCT FROM NEW.checkout_source
      OR OLD.checkout_ref IS DISTINCT FROM NEW.checkout_ref
      OR OLD.config_source IS DISTINCT FROM NEW.config_source
      OR OLD.config_ref IS DISTINCT FROM NEW.config_ref
      OR OLD.snapshot_sha256 IS DISTINCT FROM NEW.snapshot_sha256
      OR OLD.patch_sha256 IS DISTINCT FROM NEW.patch_sha256
      OR OLD.request_fingerprint IS DISTINCT FROM NEW.request_fingerprint
      OR OLD.created_at IS DISTINCT FROM NEW.created_at
      OR (OLD.triggering_at IS NOT NULL AND OLD.triggering_at IS DISTINCT FROM NEW.triggering_at)
      OR (OLD.triggered_at IS NOT NULL AND OLD.triggered_at IS DISTINCT FROM NEW.triggered_at)
      OR (OLD.circleci_pipeline_id IS NOT NULL AND OLD.circleci_pipeline_id IS DISTINCT FROM NEW.circleci_pipeline_id)
      OR NOT (
        (OLD.state = 'prepared' AND NEW.state = 'triggering')
        OR (OLD.state = 'triggering' AND NEW.state IN ('triggered','rejected','uncertain'))
        OR (OLD.state = 'uncertain' AND NEW.state = 'triggered')
      )
    THEN
        RAISE EXCEPTION 'invalid CircleCI pipeline dispatch transition or immutable-field mutation';
    END IF;

    IF OLD.state = 'prepared' AND NEW.state = 'triggering'
      AND (NEW.triggering_at IS NULL OR NEW.failure_code IS NOT NULL
        OR NEW.triggered_at IS NOT NULL OR NEW.circleci_pipeline_id IS NOT NULL)
    THEN
        RAISE EXCEPTION 'triggering transition requires only its reservation timestamp';
    END IF;

    IF OLD.state = 'triggering' AND NEW.state = 'triggered'
      AND (NEW.triggered_at IS NULL OR NEW.circleci_pipeline_id IS NULL OR NEW.failure_code IS NOT NULL)
    THEN
        RAISE EXCEPTION 'triggered transition requires pipeline UUID and acknowledgement timestamp';
    END IF;

    IF OLD.state = 'triggering' AND NEW.state IN ('rejected','uncertain')
      AND (NEW.failure_code IS NULL OR NEW.triggered_at IS NOT NULL OR NEW.circleci_pipeline_id IS NOT NULL)
    THEN
        RAISE EXCEPTION 'rejected or uncertain transition requires a normalized failure code only';
    END IF;

    IF OLD.state = 'uncertain' AND NEW.state = 'triggered'
      AND (NEW.circleci_pipeline_id IS NULL OR NEW.triggered_at IS NULL OR NEW.failure_code IS NOT NULL)
    THEN
        RAISE EXCEPTION 'uncertain reconciliation requires a unique pipeline UUID and acknowledgement timestamp';
    END IF;

    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION omnis.resolve_circleci_exchange_scope(
    p_attempt_id UUID,
    p_project_id UUID,
    p_project_slug TEXT,
    p_pipeline_definition_id UUID,
    p_worker_id TEXT
)
RETURNS TABLE (tenant_id UUID, principal_id UUID)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, omnis
SET row_security = off
AS $function$
    SELECT dispatch.tenant_id, dispatch.principal_id
      FROM omnis.tenant_circleci_pipeline_dispatch AS dispatch
      JOIN omnis.tenant_validation_dispatch AS parent
        ON parent.tenant_id = dispatch.tenant_id
       AND parent.attempt_id = dispatch.attempt_id
      JOIN omnis.tenant_membership AS membership
        ON membership.tenant_id = dispatch.tenant_id
       AND membership.principal_id = dispatch.principal_id
      JOIN omnis.principal AS principal
        ON principal.principal_id = dispatch.principal_id
      JOIN omnis.tenant AS tenant
        ON tenant.tenant_id = dispatch.tenant_id
     WHERE dispatch.attempt_id = p_attempt_id
       AND dispatch.circleci_project_id = p_project_id
       AND dispatch.circleci_project_slug = p_project_slug
       AND dispatch.pipeline_definition_id = p_pipeline_definition_id
       AND dispatch.state = 'triggered'
       AND parent.worker_id = p_worker_id
       AND parent.state IN ('published', 'running')
       AND membership.status = 'active'
       AND principal.status = 'active'
       AND tenant.status = 'active'
     LIMIT 1;
$function$;

REVOKE ALL ON FUNCTION omnis.resolve_circleci_exchange_scope(UUID, UUID, TEXT, UUID, TEXT)
    FROM PUBLIC;

DO $grants$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_scheduler') THEN
        GRANT EXECUTE ON FUNCTION omnis.resolve_circleci_exchange_scope(UUID, UUID, TEXT, UUID, TEXT)
            TO omnis_validation_scheduler;
    END IF;
END;
$grants$;

COMMENT ON COLUMN omnis.tenant_circleci_pipeline_dispatch.principal_id IS
    'Active tenant principal that prepared the CircleCI dispatch; immutable and used to resolve the exchange scope.';
COMMENT ON FUNCTION omnis.resolve_circleci_exchange_scope(UUID, UUID, TEXT, UUID, TEXT) IS
    'Narrow SECURITY DEFINER resolver: maps a verified CircleCI attempt/project/definition/worker to its active tenant principal without exposing cross-tenant dispatch data.';
