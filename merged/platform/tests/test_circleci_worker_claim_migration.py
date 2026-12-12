from pathlib import Path


def test_circleci_claim_migration_exposes_only_narrow_attempt_function():
    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "039_circleci_worker_claim_by_attempt.sql"
    ).read_text(encoding="utf-8")
    assert "SECURITY DEFINER" in migration
    assert "SET search_path = pg_catalog" in migration
    assert "SET row_security = off" in migration
    assert "matching_rows <> 1" in migration
    assert "dispatch.state = 'published'" in migration
    assert "SET state = 'running'" in migration
    assert "dispatch.worker_id = p_worker_id" in migration
    assert "signed_manifest->'payload'->>'attempt_id'" in migration
    assert "signed_manifest->'payload'->>'audience'" in migration
    assert "NOLOGIN NOSUPERUSER" in migration
    assert "GRANT EXECUTE ON FUNCTION omnis.claim_validation_dispatch_by_attempt(UUID, TEXT)" in migration
    assert "GRANT EXECUTE ON FUNCTION omnis.consume_validation_worker_credential(UUID, TIMESTAMPTZ)" in migration
    assert "GRANT SELECT ON omnis.tenant_validation_dispatch" not in migration
    assert "GRANT UPDATE ON omnis.tenant_validation_dispatch" not in migration
