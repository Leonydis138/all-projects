from pathlib import Path
import re


PLATFORM = Path(__file__).resolve().parents[1]
MIGRATIONS = PLATFORM / "migrations"


def test_migration_guide_covers_every_migration_and_command():
    guide = (MIGRATIONS / "README.md").read_text(encoding="utf-8")
    migration_files = sorted(
        path.name for path in MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql")
    )
    assert migration_files
    for filename in migration_files:
        assert f"`{filename}`" in guide, f"missing migration description: {filename}"
        assert f"-f {filename}" in guide, f"missing migration command: {filename}"


def test_runtime_credential_grant_is_revocation_only():
    guide = (MIGRATIONS / "README.md").read_text(encoding="utf-8")
    assert "GRANT UPDATE (revoked_at) ON omnis.api_credential TO omnis_app;" in guide
    assert not re.search(
        r"GRANT\s+[^;]*UPDATE[^;]*ON\s+omnis\.tenant_membership\s*,\s*omnis\.api_credential",
        guide,
        flags=re.IGNORECASE,
    )


def test_container_defaults_to_non_root_and_loopback_publishing():
    dockerfile = (PLATFORM / "Dockerfile").read_text(encoding="utf-8")
    compose = (PLATFORM / "docker-compose.yml").read_text(encoding="utf-8")
    assert "USER 10001:10001" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "${OMNIS_BIND_ADDRESS:-127.0.0.1}:8080:8080" in compose
    assert "read_only: true" in compose
    assert "cap_drop:" in compose and "- ALL" in compose
    assert "no-new-privileges:true" in compose


def test_evidence_postgres_fixture_applies_all_migrations_in_order():
    fixture = (PLATFORM / "tests" / "test_postgres_evidence.py").read_text(encoding="utf-8")
    migration_files = sorted(
        path.name for path in MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql")
    )
    migration_block = fixture.split("migrations = (", 1)[1].split(")", 1)[0]
    positions = [migration_block.index(f'"{filename}"') for filename in migration_files]
    assert positions == sorted(positions), "PostgreSQL fixture migrations must run in numeric order"


def test_recovery_runbook_encrypts_backups_and_restores_without_drop_flags():
    runbook = (PLATFORM / "OPERATIONS_RECOVERY.md").read_text(encoding="utf-8")
    assert "pg_dump --no-password --format=custom" in runbook
    assert "age --recipient" in runbook
    assert "pg_restore --list" in runbook
    assert "PGPASSFILE" in runbook
    assert "sha256sum --check" in runbook
    assert "GET /v1/evidence/verify" in runbook
    assert "GET /v1/tenant/evidence/verify" in runbook
    assert "GET /v1/tenant/audit/verify" in runbook
    restore_section = runbook.split("## Restore into an isolated database", 1)[1].split(
        "## Verify the recovered platform", 1
    )[0]
    restore_commands = restore_section.split("```sh", 1)[1].split("```", 1)[0]
    assert "--clean" not in restore_commands
    assert "--if-exists" not in restore_commands
    assert "isolated" in restore_section.lower()



def test_postgres_readiness_probe_is_part_of_health_contract():
    api = (PLATFORM / "omnis" / "api.py").read_text(encoding="utf-8")
    readiness = (PLATFORM / "omnis" / "postgres_readiness.py").read_text(encoding="utf-8")
    assert "check_postgres_readiness(config.DATABASE_URL)" in api
    assert "relrowsecurity" in readiness and "relforcerowsecurity" in readiness
    assert "pg_catalog.pg_policy" in readiness and "tenant_scope_present" in readiness
    assert "tenant_engineering_validation" in readiness
    assert 'database_status["ready"]' in api
