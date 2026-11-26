-- Make verified worker-result persistence idempotent per tenant/attempt.
CREATE UNIQUE INDEX IF NOT EXISTS tenant_engineering_validation_verified_attempt_uq
    ON omnis.tenant_engineering_validation (
        tenant_id,
        ((report->'result_document'->'payload'->>'attempt_id'))
    )
    WHERE report->>'schema' = 'omnis-verified-validation-evidence-v1'
      AND report->'result_document'->'payload'->>'attempt_id' IS NOT NULL;
COMMENT ON INDEX omnis.tenant_engineering_validation_verified_attempt_uq IS
    'One immutable signed worker-result envelope per tenant-scoped validation attempt.';
