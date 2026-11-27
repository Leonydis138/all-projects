-- Durable, append-only tenant CodeEvolve findings. Source text is deliberately
-- not retained: only its digest, bounded metadata and deterministic findings.
CREATE TABLE IF NOT EXISTS omnis.tenant_code_analysis (
    analysis_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES omnis.tenant(tenant_id) ON DELETE RESTRICT,
    created_by UUID NOT NULL REFERENCES omnis.principal(principal_id) ON DELETE RESTRICT,
    source_sha256 CHAR(64) NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    filename TEXT NOT NULL CHECK (length(filename) BETWEEN 1 AND 255),
    language TEXT NOT NULL CHECK (length(language) BETWEEN 1 AND 32),
    analysis JSONB NOT NULL CHECK (
        jsonb_typeof(analysis) = 'object'
        AND analysis->>'analysis_mode' = 'static_findings_only'
        AND analysis->>'source_sha256' = source_sha256
        AND analysis->>'source_executed' = 'false'
        AND analysis->>'source_modified' = 'false'
    ),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT tenant_code_analysis_tenant_id_uq UNIQUE (tenant_id, analysis_id)
);

CREATE INDEX IF NOT EXISTS tenant_code_analysis_recent_idx
    ON omnis.tenant_code_analysis (tenant_id, created_at DESC, analysis_id);

ALTER TABLE omnis.tenant_code_analysis ENABLE ROW LEVEL SECURITY;
ALTER TABLE omnis.tenant_code_analysis FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_code_analysis_read ON omnis.tenant_code_analysis;
DROP POLICY IF EXISTS tenant_code_analysis_insert ON omnis.tenant_code_analysis;

CREATE POLICY tenant_code_analysis_read ON omnis.tenant_code_analysis
 FOR SELECT USING (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND EXISTS (
        SELECT 1 FROM omnis.tenant_membership m
        JOIN omnis.principal p ON p.principal_id = m.principal_id
        JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
        WHERE m.tenant_id = tenant_code_analysis.tenant_id
          AND m.principal_id = nullif(current_setting('omnis.principal_id', true), '')::uuid
          AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    )
);

CREATE POLICY tenant_code_analysis_insert ON omnis.tenant_code_analysis
 FOR INSERT WITH CHECK (
    tenant_id = nullif(current_setting('omnis.tenant_id', true), '')::uuid
    AND created_by = nullif(current_setting('omnis.principal_id', true), '')::uuid
    AND EXISTS (
        SELECT 1 FROM omnis.tenant_membership m
        JOIN omnis.principal p ON p.principal_id = m.principal_id
        JOIN omnis.tenant t ON t.tenant_id = m.tenant_id
        WHERE m.tenant_id = tenant_code_analysis.tenant_id
          AND m.principal_id = created_by
          AND m.status = 'active' AND p.status = 'active' AND t.status = 'active'
    )
);

CREATE OR REPLACE FUNCTION omnis.reject_tenant_code_analysis_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'tenant code-analysis records are append-only';
END;
$$;

DROP TRIGGER IF EXISTS tenant_code_analysis_immutable ON omnis.tenant_code_analysis;
CREATE TRIGGER tenant_code_analysis_immutable
BEFORE UPDATE OR DELETE ON omnis.tenant_code_analysis
FOR EACH ROW EXECUTE FUNCTION omnis.reject_tenant_code_analysis_mutation();

REVOKE ALL ON omnis.tenant_code_analysis FROM PUBLIC;
REVOKE ALL ON FUNCTION omnis.reject_tenant_code_analysis_mutation() FROM PUBLIC;
