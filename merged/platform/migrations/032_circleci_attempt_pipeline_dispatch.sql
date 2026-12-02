-- CircleCI-specific pipeline dispatch ledger for existing OMNIS attempts.
-- This records external pipeline identity; it does not trigger CircleCI or create roles.
CREATE TABLE IF NOT EXISTS omnis.tenant_circleci_pipeline_dispatch (
    dispatch_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    attempt_id UUID NOT NULL,
    circleci_project_id UUID NOT NULL,
    circleci_project_slug TEXT NOT NULL
      CHECK (circleci_project_slug ~ '^gh/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$'),
    pipeline_definition_id UUID NOT NULL,
    checkout_source TEXT NOT NULL
      CHECK (checkout_source ~ '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$'),
    checkout_ref TEXT NOT NULL CHECK (checkout_ref ~ '^refs/[A-Za-z0-9_./-]+$'),
    config_source TEXT NOT NULL
      CHECK (config_source ~ '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$'),
    config_ref TEXT NOT NULL CHECK (config_ref ~ '^refs/[A-Za-z0-9_./-]+$'),
    snapshot_sha256 CHAR(64) NOT NULL CHECK (snapshot_sha256 ~ '^[0-9a-f]{64}$'),
    patch_sha256 CHAR(64) NOT NULL CHECK (patch_sha256 ~ '^[0-9a-f]{64}$'),
    request_fingerprint CHAR(64) NOT NULL CHECK (request_fingerprint ~ '^[0-9a-f]{64}$'),
    state TEXT NOT NULL DEFAULT 'prepared'
      CHECK (state IN ('prepared','triggering','triggered','rejected','uncertain')),
    circleci_pipeline_id UUID,
    failure_code TEXT CHECK (failure_code IS NULL OR failure_code ~ '^[a-z][a-z0-9_]{0,63}$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    triggering_at TIMESTAMPTZ,
    triggered_at TIMESTAMPTZ,
    FOREIGN KEY (tenant_id, attempt_id)
      REFERENCES omnis.tenant_validation_dispatch(tenant_id, attempt_id) ON DELETE RESTRICT,
    UNIQUE (tenant_id, attempt_id),
    UNIQUE (circleci_pipeline_id),
    CHECK (
      (state = 'prepared' AND triggering_at IS NULL AND triggered_at IS NULL
        AND circleci_pipeline_id IS NULL AND failure_code IS NULL)
      OR
      (state = 'triggering' AND triggering_at IS NOT NULL AND triggered_at IS NULL
        AND circleci_pipeline_id IS NULL AND failure_code IS NULL)
      OR
      (state = 'triggered' AND triggering_at IS NOT NULL AND triggered_at IS NOT NULL
        AND circleci_pipeline_id IS NOT NULL AND failure_code IS NULL)
      OR
      (state = 'rejected' AND triggering_at IS NOT NULL AND triggered_at IS NULL
        AND circleci_pipeline_id IS NULL AND failure_code IS NOT NULL)
      OR
      (state = 'uncertain' AND triggering_at IS NOT NULL AND triggered_at IS NULL
        AND circleci_pipeline_id IS NULL AND failure_code IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS tenant_circleci_pipeline_dispatch_pending_idx
  ON omnis.tenant_circleci_pipeline_dispatch(created_at, dispatch_id)
  WHERE state IN ('prepared','triggering','uncertain');

ALTER TABLE omnis.tenant_circleci_pipeline_dispatch ENABLE ROW LEVEL SECURITY;
ALTER TABLE omnis.tenant_circleci_pipeline_dispatch FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_circleci_pipeline_dispatch_read
  ON omnis.tenant_circleci_pipeline_dispatch;
DROP POLICY IF EXISTS tenant_circleci_pipeline_dispatch_insert
  ON omnis.tenant_circleci_pipeline_dispatch;
DROP POLICY IF EXISTS tenant_circleci_pipeline_dispatch_update
  ON omnis.tenant_circleci_pipeline_dispatch;

CREATE POLICY tenant_circleci_pipeline_dispatch_read
ON omnis.tenant_circleci_pipeline_dispatch FOR SELECT USING (
  tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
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

CREATE POLICY tenant_circleci_pipeline_dispatch_insert
ON omnis.tenant_circleci_pipeline_dispatch FOR INSERT WITH CHECK (
  tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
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

CREATE POLICY tenant_circleci_pipeline_dispatch_update
ON omnis.tenant_circleci_pipeline_dispatch FOR UPDATE
USING (
  tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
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
);

CREATE OR REPLACE FUNCTION omnis.enforce_circleci_pipeline_dispatch_transition()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.dispatch_id IS DISTINCT FROM NEW.dispatch_id
    OR OLD.tenant_id IS DISTINCT FROM NEW.tenant_id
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

DROP TRIGGER IF EXISTS tenant_circleci_pipeline_dispatch_transition
  ON omnis.tenant_circleci_pipeline_dispatch;
CREATE TRIGGER tenant_circleci_pipeline_dispatch_transition
BEFORE UPDATE ON omnis.tenant_circleci_pipeline_dispatch
FOR EACH ROW EXECUTE FUNCTION omnis.enforce_circleci_pipeline_dispatch_transition();

REVOKE ALL ON omnis.tenant_circleci_pipeline_dispatch FROM PUBLIC;
REVOKE ALL ON FUNCTION omnis.enforce_circleci_pipeline_dispatch_transition() FROM PUBLIC;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_scheduler') THEN
    EXECUTE 'GRANT USAGE ON SCHEMA omnis TO omnis_validation_scheduler';
    EXECUTE 'GRANT SELECT, INSERT ON omnis.tenant_circleci_pipeline_dispatch TO omnis_validation_scheduler';
    EXECUTE 'GRANT UPDATE (state, triggering_at, triggered_at, circleci_pipeline_id, failure_code) ON omnis.tenant_circleci_pipeline_dispatch TO omnis_validation_scheduler';
  END IF;
END;
$$;

COMMENT ON TABLE omnis.tenant_circleci_pipeline_dispatch IS
  'Tenant-scoped one-time mapping from an existing OMNIS validation attempt to a CircleCI pipeline. Uncertain trigger outcomes are non-retryable and require authenticated reconciliation.';
