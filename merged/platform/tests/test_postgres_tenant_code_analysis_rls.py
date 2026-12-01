"""Live PostgreSQL RLS and append-only tests for CodeEvolve analysis records.

Set OMNIS_TEST_DATABASE_URL to a disposable PostgreSQL database. The suite
applies migrations 001-028 and uses a non-owner, non-BYPASSRLS runtime role.
"""
from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pytest

DSN = os.environ.get("OMNIS_TEST_DATABASE_URL", "").strip()
ROLE = "omnis_tenant_code_analysis_rls_test"
MIGRATIONS = (
    "001_evidence_and_audit.sql", "002_ledger_immutability.sql",
    "003_audit_event_canonical_payload.sql", "004_evidence_idempotency.sql",
    "005_case_insensitive_source_uri.sql", "006_tenant_identity.sql",
    "007_tenant_evidence.sql", "008_identity_row_security.sql",
    "009_tenant_bound_credentials.sql", "010_tenant_audit.sql",
    "011_tenant_decision_rules.sql", "012_tenant_assistant_conversations.sql",
    "013_tenant_usage_metering.sql", "014_tenant_usage_policy_member_reads.sql",
    "015_tenant_audit_active_actor.sql", "016_tenant_evidence_and_rules_active_actor.sql",
    "017_tenant_lifecycle_storage_rls.sql", "018_tenant_engineering_jobs.sql",
    "019_tenant_engineering_validation_evidence.sql",
    "020_engineering_validation_parent_lock.sql",
    "021_tenant_validation_nonce_registry.sql",
    "022_verified_validation_attempt_idempotency.sql",
    "023_tenant_validation_dispatch_ledger.sql",
    "024_validation_dispatch_proposed_job_guard.sql",
    "025_validation_dispatch_role_authority.sql",
    "026_postgres_validation_queue.sql",
    "027_approval_requires_passed_validation.sql",
    "028_tenant_code_analysis.sql",
    "029_tenant_api_key_auth_lookup.sql",
)


@pytest.fixture(scope="session")
def code_analysis_dsn():
    if not DSN:
        pytest.skip("OMNIS_TEST_DATABASE_URL is not configured")
    psycopg = pytest.importorskip("psycopg")
    migration_dir = Path(__file__).resolve().parents[1] / "migrations"
    with psycopg.connect(DSN, autocommit=True) as db:
        for name in MIGRATIONS:
            script = (migration_dir / name).read_text(encoding="utf-8")
            if name == "004_evidence_idempotency.sql":
                marker = "CREATE UNIQUE INDEX CONCURRENTLY"
                if script.count(marker) != 1:
                    raise RuntimeError("migration 004 must contain exactly one concurrent index statement")
                before, index = script.split(marker, 1)
                db.execute(before)
                db.execute(marker + index)
            else:
                db.execute(script)
        db.execute(
            f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}') "
            f"THEN CREATE ROLE {ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS; END IF; END $$;"
        )
        db.execute(f"GRANT USAGE ON SCHEMA omnis TO {ROLE}")
        db.execute(f"GRANT SELECT, INSERT ON omnis.tenant_code_analysis TO {ROLE}")
        db.execute(f"GRANT SELECT ON omnis.tenant, omnis.principal, omnis.tenant_membership TO {ROLE}")
    return DSN


def _seed(dsn: str):
    import psycopg

    tenant_a, tenant_b = uuid4(), uuid4()
    actor_a, actor_b = uuid4(), uuid4()
    marker = uuid4().hex
    with psycopg.connect(dsn) as db:
        db.execute(
            "INSERT INTO omnis.tenant (tenant_id, slug, display_name) VALUES (%s,%s,%s),(%s,%s,%s)",
            (tenant_a, "code-a-" + marker[:16], "Code A", tenant_b, "code-b-" + marker[:16], "Code B"),
        )
        db.execute(
            "INSERT INTO omnis.principal (principal_id,email,display_name) VALUES (%s,%s,%s),(%s,%s,%s)",
            (actor_a, "code-a-" + marker + "@example.test", "A",
             actor_b, "code-b-" + marker + "@example.test", "B"),
        )
        db.execute(
            "INSERT INTO omnis.tenant_membership (tenant_id,principal_id,role,status) "
            "VALUES (%s,%s,'owner','active'),(%s,%s,'owner','active')",
            (tenant_a, actor_a, tenant_b, actor_b),
        )
    return str(tenant_a), str(actor_a), str(tenant_b), str(actor_b)


def _runtime(dsn: str):
    import psycopg

    db = psycopg.connect(dsn)
    db.execute(f"SET ROLE {ROLE}")
    return db


def _analysis(digest: str):
    return {
        "filename": "src/example.py",
        "language": "python",
        "source_sha256": digest,
        "source_bytes": 12,
        "line_count": 1,
        "findings": [],
        "analysis_mode": "static_findings_only",
        "source_executed": False,
        "source_modified": False,
        "scores": None,
    }


def test_code_analysis_records_are_tenant_isolated_and_append_only(code_analysis_dsn):
    import json
    import psycopg

    tenant_a, actor_a, tenant_b, actor_b = _seed(code_analysis_dsn)
    digest_a, digest_b = "a" * 64, "b" * 64
    with _runtime(code_analysis_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s, true)", (tenant_a,))
        db.execute("SELECT set_config('omnis.principal_id', %s, true)", (actor_a,))
        row = db.execute(
            """INSERT INTO omnis.tenant_code_analysis
               (tenant_id,created_by,source_sha256,filename,language,analysis)
               VALUES (%s,%s,%s,'src/a.py','python',%s::jsonb)
               RETURNING analysis_id""",
            (tenant_a, actor_a, digest_a, json.dumps(_analysis(digest_a))),
        ).fetchone()
        analysis_id = row[0]
        assert db.execute(
            "SELECT analysis_id FROM omnis.tenant_code_analysis WHERE tenant_id=%s",
            (tenant_b,),
        ).fetchall() == []
        db.commit()

    with _runtime(code_analysis_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s, true)", (tenant_a,))
        db.execute("SELECT set_config('omnis.principal_id', %s, true)", (actor_a,))
        with pytest.raises(psycopg.Error):
            db.execute(
                """INSERT INTO omnis.tenant_code_analysis
                   (tenant_id,created_by,source_sha256,filename,language,analysis)
                   VALUES (%s,%s,%s,'src/b.py','python',%s::jsonb)""",
                (tenant_b, actor_b, digest_b, json.dumps(_analysis(digest_b))),
            )

    with psycopg.connect(code_analysis_dsn) as db:
        assert db.execute(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
            "WHERE oid='omnis.tenant_code_analysis'::regclass"
        ).fetchone() == (True, True)
        assert db.execute(
            "SELECT has_table_privilege(%s,'omnis.tenant_code_analysis','UPDATE'), "
            "has_table_privilege(%s,'omnis.tenant_code_analysis','DELETE'), "
            "has_table_privilege(%s,'omnis.tenant_code_analysis','TRUNCATE')",
            (ROLE, ROLE, ROLE),
        ).fetchone() == (False, False, False)
        columns = {row[0] for row in db.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='omnis' AND table_name='tenant_code_analysis'"
        ).fetchall()}
        assert "source_code" not in columns and "content" not in columns
        assert "analysis" in columns and "source_sha256" in columns
        assert db.execute(
            "SELECT analysis->>'source_sha256' FROM omnis.tenant_code_analysis WHERE analysis_id=%s",
            (analysis_id,),
        ).fetchone() == (digest_a,)
