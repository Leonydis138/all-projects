"""Concurrency contract for OMNIS validation evidence and human decisions.

Requires OMNIS_TEST_DATABASE_URL pointing at a disposable PostgreSQL database.
The test proves the migration-020 row lock is held until the evidence transaction
commits, so a human decision cannot race past a validation insert.
"""
from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
import time
from uuid import uuid4

import pytest

DSN = os.environ.get("OMNIS_TEST_DATABASE_URL", "").strip()
TEST_ROLE = "omnis_engineering_concurrency_test"
MIGRATIONS = (
    "001_evidence_and_audit.sql",
    "002_ledger_immutability.sql",
    "003_audit_event_canonical_payload.sql",
    "004_evidence_idempotency.sql",
    "005_case_insensitive_source_uri.sql",
    "006_tenant_identity.sql",
    "007_tenant_evidence.sql",
    "008_identity_row_security.sql",
    "009_tenant_bound_credentials.sql",
    "010_tenant_audit.sql",
    "011_tenant_decision_rules.sql",
    "012_tenant_assistant_conversations.sql",
    "013_tenant_usage_metering.sql",
    "014_tenant_usage_policy_member_reads.sql",
    "015_tenant_audit_active_actor.sql",
    "016_tenant_evidence_and_rules_active_actor.sql",
    "017_tenant_lifecycle_storage_rls.sql",
    "018_tenant_engineering_jobs.sql",
    "019_tenant_engineering_validation_evidence.sql",
    "020_engineering_validation_parent_lock.sql",
    "021_tenant_validation_nonce_registry.sql",
    "022_verified_validation_attempt_idempotency.sql",
    "023_tenant_validation_dispatch_ledger.sql",
    "024_validation_dispatch_proposed_job_guard.sql",
    "025_validation_dispatch_role_authority.sql",
    "026_postgres_validation_queue.sql",
    "027_approval_requires_passed_validation.sql",
)


def _apply_migration(db, migration_dir: Path, name: str) -> None:
    script = (migration_dir / name).read_text(encoding="utf-8")
    if name == "004_evidence_idempotency.sql":
        marker = "CREATE UNIQUE INDEX CONCURRENTLY"
        if script.count(marker) != 1:
            raise RuntimeError("migration 004 must contain exactly one concurrent unique-index statement")
        before, after = script.split(marker, 1)
        db.execute(before)
        db.execute(marker + after)
    else:
        db.execute(script)


@pytest.fixture(scope="session")
def postgres_dsn():
    if not DSN:
        pytest.skip("OMNIS_TEST_DATABASE_URL is not configured")
    psycopg = pytest.importorskip("psycopg")
    migration_dir = Path(__file__).resolve().parents[1] / "migrations"
    with psycopg.connect(DSN, autocommit=True) as db:
        for migration in MIGRATIONS:
            _apply_migration(db, migration_dir, migration)
        db.execute(
            f"""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{TEST_ROLE}') THEN
                    CREATE ROLE {TEST_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS;
                END IF;
            END
            $$;
            """
        )
        db.execute(f"GRANT USAGE ON SCHEMA omnis TO {TEST_ROLE}")
        db.execute(
            f"GRANT SELECT ON omnis.tenant, omnis.principal, omnis.tenant_membership, "
            f"omnis.tenant_engineering_job TO {TEST_ROLE}"
        )
        db.execute(f"GRANT UPDATE ON omnis.tenant_engineering_job TO {TEST_ROLE}")
        db.execute(f"GRANT SELECT, INSERT ON omnis.tenant_engineering_validation TO {TEST_ROLE}")
    return DSN


def _runtime_connection(dsn: str, tenant_id: str, principal_id: str):
    import psycopg

    db = psycopg.connect(dsn)
    db.execute(f"SET ROLE {TEST_ROLE}")
    db.execute("SELECT set_config('omnis.tenant_id', %s, true)", (tenant_id,))
    db.execute("SELECT set_config('omnis.principal_id', %s, true)", (principal_id,))
    return db


def _seed_proposal(dsn: str):
    import psycopg

    tenant_id, principal_id, job_id = uuid4(), uuid4(), uuid4()
    patch = "diff --git a/example.py b/example.py\n+print('validated')\n"
    proposal = {
        "title": "Validation/review serialization",
        "objective": "Prove evidence insertion serializes with human decisions.",
        "repository": "example/project",
        "base_ref": "main",
        "plan": ["Run isolated validation"],
        "patch": patch,
    }
    proposal_json = json.dumps(proposal, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    proposal_digest = hashlib.sha256(proposal_json.encode("utf-8")).hexdigest()
    report = {"schema": "omnis-validation-report-v1", "result": "passed", "checks": 1}
    with psycopg.connect(dsn) as db:
        db.execute(
            "INSERT INTO omnis.tenant (tenant_id, slug, display_name) VALUES (%s, %s, %s)",
            (tenant_id, "race-" + tenant_id.hex[:20], "Concurrency test tenant"),
        )
        db.execute(
            "INSERT INTO omnis.principal (principal_id, email, display_name) VALUES (%s, %s, %s)",
            (principal_id, f"race-{principal_id.hex}@example.test", "Concurrency test actor"),
        )
        db.execute(
            "INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status) "
            "VALUES (%s, %s, 'owner', 'active')",
            (tenant_id, principal_id),
        )
        db.execute(
            "INSERT INTO omnis.tenant_engineering_job "
            "(job_id, tenant_id, proposal, proposal_sha256, created_by) "
            "VALUES (%s, %s, %s::jsonb, %s, %s)",
            (job_id, tenant_id, json.dumps(proposal), proposal_digest, principal_id),
        )
        report_digest = db.execute(
            "SELECT encode(public.digest(convert_to(%s::jsonb::text, 'UTF8'), 'sha256'), 'hex')",
            (json.dumps(report),),
        ).fetchone()[0]
    return {
        "tenant_id": str(tenant_id),
        "principal_id": str(principal_id),
        "job_id": str(job_id),
        "proposal_digest": proposal_digest,
        "patch_digest": hashlib.sha256(patch.encode("utf-8")).hexdigest(),
        "report": report,
        "report_digest": report_digest,
    }


def test_validation_insert_holds_parent_lock_until_commit(postgres_dsn):
    """A reviewer UPDATE must wait for a concurrent evidence INSERT to commit."""
    import psycopg

    seeded = _seed_proposal(postgres_dsn)
    evidence_inserted = Event()
    allow_worker_commit = Event()
    reviewer_started = Event()

    def validation_worker():
        with _runtime_connection(postgres_dsn, seeded["tenant_id"], seeded["principal_id"]) as db:
            db.execute(
                """
                INSERT INTO omnis.tenant_engineering_validation
                    (tenant_id, job_id, proposal_sha256, patch_sha256, status,
                     runner_id, runner_version, actor_id, started_at, completed_at,
                     report, report_sha256)
                VALUES (%s, %s, %s, %s, 'passed', 'race-test-worker', '1.0.0',
                        %s, now(), now(), %s::jsonb, %s)
                """,
                (
                    seeded["tenant_id"], seeded["job_id"], seeded["proposal_digest"],
                    seeded["patch_digest"], seeded["principal_id"],
                    json.dumps(seeded["report"]), seeded["report_digest"],
                ),
            )
            # The INSERT trigger has acquired FOR SHARE on the parent row.
            evidence_inserted.set()
            if not allow_worker_commit.wait(timeout=10):
                raise TimeoutError("test did not release validation transaction")
        return "evidence_committed"

    def human_reviewer():
        if not evidence_inserted.wait(timeout=10):
            raise TimeoutError("validation worker did not insert evidence")
        with _runtime_connection(postgres_dsn, seeded["tenant_id"], seeded["principal_id"]) as db:
            db.execute("SET application_name = 'omnis-validation-race-reviewer'")
            reviewer_started.set()
            db.execute(
                """
                UPDATE omnis.tenant_engineering_job
                   SET status = 'approved', decided_by = %s,
                       decided_at = now(), decision_note = 'Reviewed after validation evidence'
                 WHERE tenant_id = %s AND job_id = %s
                """,
                (seeded["principal_id"], seeded["tenant_id"], seeded["job_id"]),
            )
        return "decision_committed"

    with ThreadPoolExecutor(max_workers=2) as pool:
        worker = pool.submit(validation_worker)
        reviewer = pool.submit(human_reviewer)
        try:
            assert evidence_inserted.wait(timeout=10), "validation insert did not reach trigger"
            assert reviewer_started.wait(timeout=10), "reviewer did not start"
            # Observe PostgreSQL's lock wait directly rather than infer it from scheduling.
            deadline = time.monotonic() + 5
            waiting = False
            while time.monotonic() < deadline:
                with psycopg.connect(postgres_dsn) as observer:
                    state = observer.execute(
                        "SELECT wait_event_type FROM pg_stat_activity "
                        "WHERE application_name = 'omnis-validation-race-reviewer' "
                        "AND state = 'active' ORDER BY query_start DESC LIMIT 1"
                    ).fetchone()
                if state and state[0] == 'Lock':
                    waiting = True
                    break
                time.sleep(0.05)
            assert waiting, 'reviewer UPDATE was not observed waiting on the parent-row lock'
        finally:
            allow_worker_commit.set()
        assert worker.result(timeout=10) == "evidence_committed"
        assert reviewer.result(timeout=10) == "decision_committed"

    with psycopg.connect(postgres_dsn) as db:
        status = db.execute(
            "SELECT status FROM omnis.tenant_engineering_job WHERE job_id = %s",
            (seeded["job_id"],),
        ).fetchone()[0]
        evidence_count = db.execute(
            "SELECT count(*) FROM omnis.tenant_engineering_validation WHERE job_id = %s",
            (seeded["job_id"],),
        ).fetchone()[0]
    assert status == "approved"
    assert evidence_count == 1



def test_validation_insert_is_rejected_after_human_decision(postgres_dsn):
    """Evidence cannot be attached after approval has already committed."""
    import psycopg

    seeded = _seed_proposal(postgres_dsn)
    with _runtime_connection(postgres_dsn, seeded["tenant_id"], seeded["principal_id"]) as db:
        db.execute(
            """
            UPDATE omnis.tenant_engineering_job
               SET status = 'approved', decided_by = %s,
                   decided_at = now(), decision_note = 'Approved before worker evidence'
             WHERE tenant_id = %s AND job_id = %s
            """,
            (seeded["principal_id"], seeded["tenant_id"], seeded["job_id"]),
        )

    with pytest.raises(psycopg.Error, match="current proposed job digest"):
        with _runtime_connection(postgres_dsn, seeded["tenant_id"], seeded["principal_id"]) as db:
            db.execute(
                """
                INSERT INTO omnis.tenant_engineering_validation
                    (tenant_id, job_id, proposal_sha256, patch_sha256, status,
                     runner_id, runner_version, actor_id, started_at, completed_at,
                     report, report_sha256)
                VALUES (%s, %s, %s, %s, 'passed', 'late-worker', '1.0.0',
                        %s, now(), now(), %s::jsonb, %s)
                """,
                (
                    seeded["tenant_id"], seeded["job_id"], seeded["proposal_digest"],
                    seeded["patch_digest"], seeded["principal_id"],
                    json.dumps(seeded["report"]), seeded["report_digest"],
                ),
            )

    with psycopg.connect(postgres_dsn) as db:
        status = db.execute(
            "SELECT status FROM omnis.tenant_engineering_job WHERE job_id = %s",
            (seeded["job_id"],),
        ).fetchone()[0]
        evidence_count = db.execute(
            "SELECT count(*) FROM omnis.tenant_engineering_validation WHERE job_id = %s",
            (seeded["job_id"],),
        ).fetchone()[0]
    assert status == "approved"
    assert evidence_count == 0
