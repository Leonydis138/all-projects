-- Durable, immutable evidence that both scheduler artifacts were uploaded
-- and their HTTPS receipts matched the exact bytes before queue publication.
DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname = current_user AND rolbypassrls
    ) THEN
        RAISE EXCEPTION
            'migration 036 requires a BYPASSRLS migration owner for the SECURITY DEFINER receipt gate';
    END IF;
END;
$migration$;

CREATE TABLE IF NOT EXISTS omnis.tenant_validation_artifact_receipt (
    tenant_id UUID NOT NULL,
    attempt_id UUID NOT NULL,
    artifact_name TEXT NOT NULL CHECK (artifact_name IN ('snapshot.tar', 'patch.diff')),
    sha256 CHAR(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size_bytes BIGINT NOT NULL CHECK (size_bytes BETWEEN 1 AND 134217728),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, attempt_id, artifact_name),
    FOREIGN KEY (tenant_id, attempt_id)
      REFERENCES omnis.tenant_validation_dispatch(tenant_id, attempt_id) ON DELETE RESTRICT
);

ALTER TABLE omnis.tenant_validation_artifact_receipt ENABLE ROW LEVEL SECURITY;
ALTER TABLE omnis.tenant_validation_artifact_receipt FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_validation_artifact_receipt_read
    ON omnis.tenant_validation_artifact_receipt;
CREATE POLICY tenant_validation_artifact_receipt_read
    ON omnis.tenant_validation_artifact_receipt FOR SELECT USING (
      tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
      AND EXISTS (
        SELECT 1
          FROM omnis.tenant_membership m
          JOIN omnis.principal p ON p.principal_id = m.principal_id
          JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
         WHERE m.tenant_id = tenant_validation_artifact_receipt.tenant_id
           AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
           AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
      )
    );
REVOKE ALL ON omnis.tenant_validation_artifact_receipt FROM PUBLIC;

CREATE OR REPLACE FUNCTION omnis.reject_validation_artifact_receipt_mutation()
RETURNS trigger LANGUAGE plpgsql AS $function$
BEGIN
    RAISE EXCEPTION 'validation artifact receipts are append-only';
END;
$function$;
REVOKE ALL ON FUNCTION omnis.reject_validation_artifact_receipt_mutation() FROM PUBLIC;
DROP TRIGGER IF EXISTS tenant_validation_artifact_receipt_immutable
    ON omnis.tenant_validation_artifact_receipt;
CREATE TRIGGER tenant_validation_artifact_receipt_immutable
    BEFORE UPDATE OR DELETE ON omnis.tenant_validation_artifact_receipt
    FOR EACH ROW EXECUTE FUNCTION omnis.reject_validation_artifact_receipt_mutation();

CREATE OR REPLACE FUNCTION omnis.record_validation_scheduler_artifact_receipts(
    p_tenant_id UUID,
    p_principal_id UUID,
    p_attempt_id UUID,
    p_receipts JSONB
)
RETURNS BOOLEAN
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $function$
DECLARE
    receipt JSONB;
    receipt_name TEXT;
    receipt_digest TEXT;
    receipt_size BIGINT;
    distinct_names INTEGER;
    current_tenant UUID;
    current_principal UUID;
BEGIN
    current_tenant := nullif(current_setting('omnis.tenant_id', true), '')::uuid;
    current_principal := nullif(current_setting('omnis.principal_id', true), '')::uuid;
    IF p_tenant_id IS NULL OR p_principal_id IS NULL OR p_attempt_id IS NULL
       OR current_tenant IS DISTINCT FROM p_tenant_id
       OR current_principal IS DISTINCT FROM p_principal_id
       OR jsonb_typeof(p_receipts) IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'artifact receipt request scope or shape is invalid';
    END IF;
    IF jsonb_array_length(p_receipts) <> 2 THEN
        RAISE EXCEPTION 'exactly two artifact receipts are required';
    END IF;

    IF NOT EXISTS (
        SELECT 1
          FROM omnis.tenant_membership m
          JOIN omnis.principal p ON p.principal_id = m.principal_id
          JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
         WHERE m.tenant_id = p_tenant_id AND m.principal_id = p_principal_id
           AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    ) THEN
        RAISE EXCEPTION 'artifact receipt principal is not an active tenant member';
    END IF;

    -- Locking the parent serializes receipt persistence against prepared ->
    -- publishing. The publisher cannot pass the state gate before this commits.
    PERFORM 1
      FROM omnis.tenant_validation_dispatch d
     WHERE d.tenant_id = p_tenant_id AND d.attempt_id = p_attempt_id
       AND d.state = 'prepared'
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'artifact receipts require an existing prepared dispatch';
    END IF;

    SELECT count(DISTINCT item->>'artifact_name')
      INTO distinct_names
      FROM jsonb_array_elements(p_receipts) AS items(item);
    IF distinct_names <> 2 THEN
        RAISE EXCEPTION 'exactly one receipt per supported artifact is required';
    END IF;

    FOR receipt IN SELECT item FROM jsonb_array_elements(p_receipts) AS items(item)
    LOOP
        IF jsonb_typeof(receipt) IS DISTINCT FROM 'object'
           OR (SELECT count(*) FROM jsonb_object_keys(receipt)) <> 4
           OR NOT (receipt ?& ARRAY['attempt_id','artifact_name','sha256','size_bytes']) THEN
            RAISE EXCEPTION 'artifact receipt object shape is invalid';
        END IF;
        receipt_name := receipt->>'artifact_name';
        receipt_digest := receipt->>'sha256';
        IF receipt->>'attempt_id' IS DISTINCT FROM p_attempt_id::text
           OR jsonb_typeof(receipt->'artifact_name') IS DISTINCT FROM 'string'
           OR receipt_name IS NULL
           OR receipt_name NOT IN ('snapshot.tar', 'patch.diff')
           OR jsonb_typeof(receipt->'sha256') IS DISTINCT FROM 'string'
           OR receipt_digest IS NULL
           OR receipt_digest !~ '^[0-9a-f]{64}$'
           OR jsonb_typeof(receipt->'size_bytes') IS DISTINCT FROM 'number'
           OR receipt->>'size_bytes' IS NULL
           OR receipt->>'size_bytes' !~ '^[1-9][0-9]{0,8}$' THEN
            RAISE EXCEPTION 'artifact receipt identity, digest, or size is invalid';
        END IF;
        receipt_size := (receipt->>'size_bytes')::bigint;
        IF receipt_size > 134217728 THEN
            RAISE EXCEPTION 'artifact receipt exceeds the configured size limit';
        END IF;
        INSERT INTO omnis.tenant_validation_artifact_receipt
            (tenant_id, attempt_id, artifact_name, sha256, size_bytes)
        VALUES (p_tenant_id, p_attempt_id, receipt_name, receipt_digest, receipt_size);
    END LOOP;
    RETURN TRUE;
END;
$function$;

REVOKE ALL ON FUNCTION omnis.record_validation_scheduler_artifact_receipts(UUID, UUID, UUID, JSONB) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_scheduler') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA omnis TO omnis_validation_scheduler';
        EXECUTE 'GRANT EXECUTE ON FUNCTION omnis.record_validation_scheduler_artifact_receipts(UUID, UUID, UUID, JSONB) TO omnis_validation_scheduler';
    END IF;
END;
$$;

COMMENT ON TABLE omnis.tenant_validation_artifact_receipt IS
    'Append-only verified receipts for both scheduler artifacts, committed while the dispatch is still prepared and before queue publication.';
COMMENT ON FUNCTION omnis.record_validation_scheduler_artifact_receipts(UUID, UUID, UUID, JSONB) IS
    'Records exactly two validated artifact receipts for an active tenant principal and an existing prepared attempt; callable only by the dedicated scheduler role.';

           OR receipt->>'size_bytes' IS NULL
           OR receipt->>'size_bytes' !~ '^[1-9][0-9]{0,8}
            RAISE EXCEPTION 'artifact receipt identity, digest, or size is invalid';
        END IF;
        receipt_size := (receipt->>'size_bytes')::bigint;
        IF receipt_size > 134217728 THEN
            RAISE EXCEPTION 'artifact receipt exceeds the configured size limit';
        END IF;
        INSERT INTO omnis.tenant_validation_artifact_receipt
            (tenant_id, attempt_id, artifact_name, sha256, size_bytes)
        VALUES (p_tenant_id, p_attempt_id, receipt_name, receipt_digest, receipt_size);
    END LOOP;
    RETURN TRUE;
END;
$function$;

REVOKE ALL ON FUNCTION omnis.record_validation_scheduler_artifact_receipts(UUID, UUID, UUID, JSONB) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_scheduler') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA omnis TO omnis_validation_scheduler';
        EXECUTE 'GRANT EXECUTE ON FUNCTION omnis.record_validation_scheduler_artifact_receipts(UUID, UUID, UUID, JSONB) TO omnis_validation_scheduler';
    END IF;
END;
$$;

COMMENT ON TABLE omnis.tenant_validation_artifact_receipt IS
    'Append-only verified receipts for both scheduler artifacts, committed while the dispatch is still prepared and before queue publication.';
COMMENT ON FUNCTION omnis.record_validation_scheduler_artifact_receipts(UUID, UUID, UUID, JSONB) IS
    'Records exactly two validated artifact receipts for an active tenant principal and an existing prepared attempt; callable only by the dedicated scheduler role.';
 THEN
            RAISE EXCEPTION 'artifact receipt identity, digest, or size is invalid';
        END IF;
        receipt_size := (receipt->>'size_bytes')::bigint;
        IF receipt_size > 134217728 THEN
            RAISE EXCEPTION 'artifact receipt exceeds the configured size limit';
        END IF;
        INSERT INTO omnis.tenant_validation_artifact_receipt
            (tenant_id, attempt_id, artifact_name, sha256, size_bytes)
        VALUES (p_tenant_id, p_attempt_id, receipt_name, receipt_digest, receipt_size);
    END LOOP;
    RETURN TRUE;
END;
$function$;

REVOKE ALL ON FUNCTION omnis.record_validation_scheduler_artifact_receipts(UUID, UUID, UUID, JSONB) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_scheduler') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA omnis TO omnis_validation_scheduler';
        EXECUTE 'GRANT EXECUTE ON FUNCTION omnis.record_validation_scheduler_artifact_receipts(UUID, UUID, UUID, JSONB) TO omnis_validation_scheduler';
    END IF;
END;
$$;

COMMENT ON TABLE omnis.tenant_validation_artifact_receipt IS
    'Append-only verified receipts for both scheduler artifacts, committed while the dispatch is still prepared and before queue publication.';
COMMENT ON FUNCTION omnis.record_validation_scheduler_artifact_receipts(UUID, UUID, UUID, JSONB) IS
    'Records exactly two validated artifact receipts for an active tenant principal and an existing prepared attempt; callable only by the dedicated scheduler role.';
