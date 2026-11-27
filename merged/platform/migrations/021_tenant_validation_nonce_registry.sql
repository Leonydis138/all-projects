-- Durable, tenant-scoped, one-time validation manifest nonce registry.
-- The scheduler provisions and consumes a nonce before publishing a manifest.
-- Raw nonce values are never stored; only the SHA-256 digest is persisted.
CREATE TABLE IF NOT EXISTS omnis.tenant_validation_nonce (
    nonce_sha256 CHAR(64) PRIMARY KEY
        CHECK (nonce_sha256 ~ '^[0-9a-f]{64}$'),
    tenant_id UUID NOT NULL REFERENCES omnis.tenant(tenant_id) ON DELETE RESTRICT,
    attempt_id UUID NOT NULL,
    audience TEXT NOT NULL
        CHECK (audience ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'),
    issued_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    CONSTRAINT tenant_validation_nonce_attempt_uq UNIQUE (tenant_id, attempt_id),
    CONSTRAINT tenant_validation_nonce_expiry_ck CHECK (expires_at > issued_at),
    CONSTRAINT tenant_validation_nonce_consumption_ck
        CHECK (consumed_at IS NULL OR consumed_at >= issued_at)
);

CREATE INDEX IF NOT EXISTS tenant_validation_nonce_expiry_idx
    ON omnis.tenant_validation_nonce (expires_at)
    WHERE consumed_at IS NULL;

ALTER TABLE omnis.tenant_validation_nonce ENABLE ROW LEVEL SECURITY;
ALTER TABLE omnis.tenant_validation_nonce FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_validation_nonce_read ON omnis.tenant_validation_nonce;
CREATE POLICY tenant_validation_nonce_read ON omnis.tenant_validation_nonce
 FOR SELECT USING (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND EXISTS (
        SELECT 1 FROM omnis.tenant_membership m
        JOIN omnis.principal p ON p.principal_id = m.principal_id
        JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
        WHERE m.tenant_id = tenant_validation_nonce.tenant_id
          AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
          AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    )
);

DROP POLICY IF EXISTS tenant_validation_nonce_insert ON omnis.tenant_validation_nonce;
CREATE POLICY tenant_validation_nonce_insert ON omnis.tenant_validation_nonce
 FOR INSERT WITH CHECK (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND EXISTS (
        SELECT 1 FROM omnis.tenant_membership m
        JOIN omnis.principal p ON p.principal_id = m.principal_id
        JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
        WHERE m.tenant_id = tenant_validation_nonce.tenant_id
          AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
          AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    )
);

DROP POLICY IF EXISTS tenant_validation_nonce_update ON omnis.tenant_validation_nonce;
CREATE POLICY tenant_validation_nonce_update ON omnis.tenant_validation_nonce
 FOR UPDATE USING (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND EXISTS (
        SELECT 1 FROM omnis.tenant_membership m
        JOIN omnis.principal p ON p.principal_id = m.principal_id
        JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
        WHERE m.tenant_id = tenant_validation_nonce.tenant_id
          AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
          AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    )
) WITH CHECK (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
);

CREATE OR REPLACE FUNCTION omnis.enforce_tenant_validation_nonce_consumption()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.nonce_sha256 IS DISTINCT FROM NEW.nonce_sha256
       OR OLD.tenant_id IS DISTINCT FROM NEW.tenant_id
       OR OLD.attempt_id IS DISTINCT FROM NEW.attempt_id
       OR OLD.audience IS DISTINCT FROM NEW.audience
       OR OLD.issued_at IS DISTINCT FROM NEW.issued_at
       OR OLD.expires_at IS DISTINCT FROM NEW.expires_at
       OR OLD.consumed_at IS NOT NULL
       OR NEW.consumed_at IS NULL
    THEN
        RAISE EXCEPTION 'validation nonce permits only one-time consumption';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS tenant_validation_nonce_consume_only ON omnis.tenant_validation_nonce;
CREATE TRIGGER tenant_validation_nonce_consume_only
BEFORE UPDATE ON omnis.tenant_validation_nonce
FOR EACH ROW EXECUTE FUNCTION omnis.enforce_tenant_validation_nonce_consumption();

CREATE OR REPLACE FUNCTION omnis.consume_tenant_validation_nonce(
    p_tenant_id UUID,
    p_attempt_id UUID,
    p_audience TEXT,
    p_nonce_sha256 TEXT
) RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, omnis
AS $$
DECLARE
    consumed_count INTEGER;
BEGIN
    IF p_nonce_sha256 IS NULL OR p_nonce_sha256 !~ '^[0-9a-f]{64}$' THEN
        RETURN FALSE;
    END IF;

    UPDATE omnis.tenant_validation_nonce
       SET consumed_at = clock_timestamp()
     WHERE tenant_id = p_tenant_id
       AND attempt_id = p_attempt_id
       AND audience = p_audience
       AND nonce_sha256 = p_nonce_sha256
       AND consumed_at IS NULL
       AND expires_at > clock_timestamp();

    GET DIAGNOSTICS consumed_count = ROW_COUNT;
    RETURN consumed_count = 1;
END;
$$;

REVOKE ALL ON omnis.tenant_validation_nonce FROM PUBLIC;
REVOKE ALL ON FUNCTION omnis.enforce_tenant_validation_nonce_consumption() FROM PUBLIC;
REVOKE ALL ON FUNCTION omnis.consume_tenant_validation_nonce(UUID, UUID, TEXT, TEXT) FROM PUBLIC;
