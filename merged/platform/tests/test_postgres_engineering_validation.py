"""PostgreSQL integration tests for immutable engineering validation evidence."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from omnis.engineering_jobs import EngineeringJobError, EngineeringJobStore

DSN = os.environ.get("OMNIS_TEST_DATABASE_URL", "").strip()
TEST_ROLE = "omnis_validation_evidence_test"
APP_ROLE = "omnis_app_engineering_test"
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
        schema_change, index_build = script.split(marker, 1)
        db.execute(schema_change)
        db.execute(marker + index_build)
        return
    db.execute(script)


@pytest.fixture(scope="session")
def validation_dsn():
    if not DSN:
        pytest.skip("OMNIS_TEST_DATABASE_URL is not configured")
    psycopg = pytest.importorskip("psycopg")
    migration_dir = Path(__file__).resolve().parents[1] / "migrations"
    with psycopg.connect(DSN, autocommit=True) as db:
        for name in MIGRATIONS:
            _apply_migration(db, migration_dir, name)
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
        db.execute(
            f"GRANT SELECT, INSERT ON omnis.tenant_engineering_validation TO {TEST_ROLE}"
        )
        # decide() takes FOR UPDATE and updates the job row, so the runtime role needs UPDATE.
        db.execute(f"GRANT UPDATE ON omnis.tenant_engineering_job TO {TEST_ROLE}")
        db.execute(
            f"GRANT SELECT, INSERT, UPDATE ON omnis.tenant_validation_dispatch TO {TEST_ROLE}"
        )
        db.execute("""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='omnis_validation_scheduler') THEN
                    CREATE ROLE omnis_validation_scheduler NOLOGIN NOSUPERUSER NOBYPASSRLS;
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='omnis_validation_collector') THEN
                    CREATE ROLE omnis_validation_collector NOLOGIN NOSUPERUSER NOBYPASSRLS;
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='omnis_validation_queue_consumer') THEN
                    CREATE ROLE omnis_validation_queue_consumer NOLOGIN NOSUPERUSER NOBYPASSRLS;
                END IF;
            END
            $$;
        """)
        db.execute("GRANT USAGE ON SCHEMA omnis TO omnis_validation_scheduler, omnis_validation_collector")
        db.execute("GRANT SELECT ON omnis.tenant, omnis.principal, omnis.tenant_membership, omnis.tenant_engineering_job TO omnis_validation_scheduler, omnis_validation_collector")
        db.execute("GRANT SELECT, INSERT, UPDATE ON omnis.tenant_validation_dispatch TO omnis_validation_scheduler")
        db.execute("GRANT SELECT ON omnis.tenant_validation_dispatch TO omnis_validation_collector")
        db.execute("GRANT UPDATE (state, completed_at) ON omnis.tenant_validation_dispatch TO omnis_validation_collector")
        db.execute("GRANT SELECT, INSERT ON omnis.tenant_engineering_validation TO omnis_validation_collector")
        db.execute("GRANT SELECT, INSERT ON omnis.audit_event TO omnis_validation_collector")
        db.execute("GRANT USAGE ON SCHEMA omnis TO omnis_validation_queue_consumer")
        db.execute("GRANT SELECT ON omnis.tenant, omnis.principal, omnis.tenant_membership, omnis.tenant_engineering_job, omnis.tenant_validation_dispatch TO omnis_validation_queue_consumer")
        db.execute("GRANT SELECT ON omnis.tenant_validation_dispatch_queue TO omnis_validation_queue_consumer")
        db.execute("GRANT UPDATE (available_at, lease_owner, lease_token, lease_expires_at, delivery_count, acked_at) ON omnis.tenant_validation_dispatch_queue TO omnis_validation_queue_consumer")
        db.execute("GRANT EXECUTE ON FUNCTION omnis.has_active_validation_dispatch(UUID, UUID) TO omnis_validation_evidence_test")
        db.execute("GRANT SELECT, INSERT ON omnis.tenant_validation_dispatch_queue TO omnis_validation_scheduler")
        db.execute("GRANT UPDATE (available_at, lease_owner, lease_token, lease_expires_at, delivery_count, acked_at) ON omnis.tenant_validation_dispatch_queue TO omnis_validation_scheduler")
        db.execute("GRANT SELECT, INSERT ON omnis.tenant_validation_nonce TO omnis_validation_scheduler")
        db.execute("GRANT UPDATE (consumed_at) ON omnis.tenant_validation_nonce TO omnis_validation_scheduler")
        db.execute("GRANT EXECUTE ON FUNCTION omnis.consume_tenant_validation_nonce(UUID, UUID, TEXT, TEXT) TO omnis_validation_scheduler")
    # Mirror the production API role's allowlist. It must not receive SELECT
    # on tenant_engineering_validation; the approval trigger owns that check.
    db.execute(
        f"""
        DO $
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                CREATE ROLE {APP_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS;
            END IF;
        END
        $;
        """
    )
    db.execute(f"GRANT USAGE ON SCHEMA omnis TO {APP_ROLE}")
    db.execute(
        f"GRANT SELECT ON omnis.tenant, omnis.principal, omnis.tenant_membership, "
        f"omnis.tenant_engineering_job TO {APP_ROLE}"
    )
    db.execute(f"GRANT UPDATE ON omnis.tenant_engineering_job TO {APP_ROLE}")
    db.execute(
        f"GRANT EXECUTE ON FUNCTION omnis.has_active_validation_dispatch(UUID, UUID) TO {APP_ROLE}"
    )
    return DSN


def _seed_job(dsn: str, suffix: str | None = None):
    import psycopg

    marker = suffix or uuid4().hex
    tenant_id, actor_id, job_id = uuid4(), uuid4(), uuid4()
    patch = "diff --git a/example.py b/example.py\n+print('validated')\n"
    proposal = {
        "title": "Validation evidence integration test",
        "objective": "Verify immutable, digest-bound validation evidence.",
        "repository": "example/project",
        "base_ref": "main",
        "plan": ["Run isolated validation"],
        "patch": patch,
    }
    canonical = json.dumps(
        proposal, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    proposal_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    with psycopg.connect(dsn) as db:
        db.execute(
            "INSERT INTO omnis.tenant (tenant_id, slug, display_name) VALUES (%s, %s, %s)",
            (tenant_id, "validation-" + marker[:20], "Validation test tenant"),
        )
        db.execute(
            "INSERT INTO omnis.principal (principal_id, email, display_name) VALUES (%s, %s, %s)",
            (actor_id, f"validation-{marker}@example.test", "Validation test actor"),
        )
        db.execute(
            "INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status) "
            "VALUES (%s, %s, 'owner', 'active')",
            (tenant_id, actor_id),
        )
        db.execute(
            "INSERT INTO omnis.tenant_engineering_job "
            "(job_id, tenant_id, proposal, proposal_sha256, created_by) "
            "VALUES (%s, %s, %s::jsonb, %s, %s)",
            (job_id, tenant_id, json.dumps(proposal), proposal_digest, actor_id),
        )
    return {
        "tenant_id": str(tenant_id),
        "actor_id": str(actor_id),
        "job_id": str(job_id),
        "proposal_sha256": proposal_digest,
        "patch_sha256": hashlib.sha256(patch.encode("utf-8")).hexdigest(),
    }


def _worker_connection(dsn: str, tenant_id: str, actor_id: str):
    import psycopg

    db = psycopg.connect(dsn)
    db.execute(f"SET ROLE {TEST_ROLE}")
    db.execute("SELECT set_config('omnis.tenant_id', %s, true)", (tenant_id,))
    db.execute("SELECT set_config('omnis.principal_id', %s, true)", (actor_id,))
    return db


def _app_connection(dsn: str):
    import psycopg
    from psycopg.rows import dict_row

    db = psycopg.connect(dsn, row_factory=dict_row)
    db.execute(f"SET ROLE {APP_ROLE}")
    return db


class _NoopAudit:
    def record_in_transaction(self, db, event_type, payload, actor=None):
        return None


def test_api_role_can_approve_without_validation_table_read_grant(validation_dsn):
    import psycopg

    job = _seed_job(validation_dsn)
    with _worker_connection(validation_dsn, job["tenant_id"], job["actor_id"]) as db:
        _insert_evidence(db, job)

    with _app_connection(validation_dsn) as db:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("SELECT validation_id FROM omnis.tenant_engineering_validation")

    store = EngineeringJobStore(
        validation_dsn,
        connect_factory=lambda: _app_connection(validation_dsn),
    )
    approved = store.decide(
        job["tenant_id"], job["actor_id"], job["job_id"],
        "approved", "Reviewed and approved", _NoopAudit(),
    )
    assert approved["status"] == "approved"


def test_api_role_gets_domain_error_when_approval_evidence_is_missing(validation_dsn):
    job = _seed_job(validation_dsn)
    store = EngineeringJobStore(
        validation_dsn,
        connect_factory=lambda: _app_connection(validation_dsn),
    )
    with pytest.raises(EngineeringJobError, match="approval requires passed validation evidence"):
        store.decide(
            job["tenant_id"], job["actor_id"], job["job_id"],
            "approved", "Reviewed and approved", _NoopAudit(),
        )


def _insert_evidence(db, job: dict, *, patch_digest: str | None = None,
                     report_digest: str | None = None):
    import psycopg

    report = {"schema": "omnis-validation-report-v1", "result": "passed", "checks": 3}
    encoded_report = json.dumps(report, sort_keys=True, separators=(",", ":"))
    expected_report_digest = db.execute(
        "SELECT encode(public.digest(convert_to(%s::jsonb::text, 'UTF8'), 'sha256'), 'hex')",
        (encoded_report,),
    ).fetchone()[0]
    now = datetime.now(timezone.utc)
    return db.execute(
        """
        INSERT INTO omnis.tenant_engineering_validation
            (tenant_id, job_id, proposal_sha256, patch_sha256, status,
             runner_id, runner_version, actor_id, started_at, completed_at,
             report, report_sha256)
        VALUES (%s, %s, %s, %s, 'passed', 'integration-runner', '1.0.0',
                %s, %s, %s, %s::jsonb, %s)
        RETURNING validation_id
        """,
        (
            job["tenant_id"], job["job_id"], job["proposal_sha256"],
            patch_digest or job["patch_sha256"], job["actor_id"],
            now, now, encoded_report, report_digest or expected_report_digest,
        ),
    ).fetchone()[0]


def test_worker_can_append_valid_digest_bound_evidence(validation_dsn):
    import psycopg

    job = _seed_job(validation_dsn)
    with _worker_connection(validation_dsn, job["tenant_id"], job["actor_id"]) as db:
        validation_id = _insert_evidence(db, job)
        row = db.execute(
            "SELECT status, patch_sha256, report_sha256 FROM omnis.tenant_engineering_validation "
            "WHERE validation_id = %s",
            (validation_id,),
        ).fetchone()
        assert row[0] == "passed"
        assert row[1] == job["patch_sha256"]
        assert len(row[2].strip()) == 64


@pytest.mark.parametrize("bad_digest", ["patch", "report"])
def test_database_rejects_tampered_patch_or_report_digest(validation_dsn, bad_digest):
    import psycopg

    job = _seed_job(validation_dsn)
    with _worker_connection(validation_dsn, job["tenant_id"], job["actor_id"]) as db:
        with pytest.raises(psycopg.Error, match="digest"):
            if bad_digest == "patch":
                _insert_evidence(db, job, patch_digest="0" * 64)
            else:
                _insert_evidence(db, job, report_digest="0" * 64)


def test_validation_evidence_is_hidden_from_another_tenant(validation_dsn):
    import psycopg

    job_a = _seed_job(validation_dsn)
    job_b = _seed_job(validation_dsn)
    with _worker_connection(validation_dsn, job_a["tenant_id"], job_a["actor_id"]) as db:
        _insert_evidence(db, job_a)
    with _worker_connection(validation_dsn, job_b["tenant_id"], job_b["actor_id"]) as db:
        rows = db.execute(
            "SELECT validation_id FROM omnis.tenant_engineering_validation "
            "WHERE tenant_id = %s",
            (job_a["tenant_id"],),
        ).fetchall()
        assert rows == []
        with pytest.raises(psycopg.Error):
            _insert_evidence(db, job_a)


def test_job_approval_requires_passed_evidence_and_freezes_validation(validation_dsn):
    import psycopg

    job = _seed_job(validation_dsn)
    with psycopg.connect(validation_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s, true)", (job["tenant_id"],))
        db.execute("SELECT set_config('omnis.principal_id', %s, true)", (job["actor_id"],))
        with pytest.raises(psycopg.Error, match="approval requires passed validation evidence"):
            db.execute(
                "UPDATE omnis.tenant_engineering_job "
                "SET status = 'approved', decided_by = %s, decided_at = now(), "
                "decision_note = 'Reviewed and approved' WHERE job_id = %s",
                (job["actor_id"], job["job_id"]),
            )
        db.rollback()

    with _worker_connection(validation_dsn, job["tenant_id"], job["actor_id"]) as db:
        _insert_evidence(db, job)

    with psycopg.connect(validation_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s, true)", (job["tenant_id"],))
        db.execute("SELECT set_config('omnis.principal_id', %s, true)", (job["actor_id"],))
        db.execute(
            "UPDATE omnis.tenant_engineering_job "
            "SET status = 'approved', decided_by = %s, decided_at = now(), "
            "decision_note = 'Reviewed and approved' WHERE job_id = %s",
            (job["actor_id"], job["job_id"]),
        )

    with _worker_connection(validation_dsn, job["tenant_id"], job["actor_id"]) as db:
        with pytest.raises(psycopg.Error, match="current proposed job digest"):
            _insert_evidence(db, job)



def test_failed_approval_releases_job_lock_for_validation(validation_dsn):
    import psycopg

    job = _seed_job(validation_dsn)
    with psycopg.connect(validation_dsn) as approver:
        approver.execute("SELECT set_config('omnis.tenant_id', %s, true)", (job["tenant_id"],))
        approver.execute("SELECT set_config('omnis.principal_id', %s, true)", (job["actor_id"],))
        with pytest.raises(psycopg.Error, match="approval requires passed validation evidence"):
            approver.execute(
                "UPDATE omnis.tenant_engineering_job "
                "SET status = 'approved', decided_by = %s, decided_at = now(), "
                "decision_note = 'Reviewed before validation' WHERE job_id = %s",
                (job["actor_id"], job["job_id"]),
            )
        approver.rollback()

    with _worker_connection(validation_dsn, job["tenant_id"], job["actor_id"]) as db:
        _insert_evidence(db, job)

    with psycopg.connect(validation_dsn) as db:
        status = db.execute(
            "SELECT status FROM omnis.tenant_engineering_job WHERE job_id = %s",
            (job["job_id"],),
        ).fetchone()[0]
        evidence_count = db.execute(
            "SELECT count(*) FROM omnis.tenant_engineering_validation WHERE job_id = %s",
            (job["job_id"],),
        ).fetchone()[0]
    assert status == "proposed"
    assert evidence_count == 1


def _runtime_dict_connection(dsn: str):
    import psycopg
    from psycopg.rows import dict_row

    db = psycopg.connect(dsn, row_factory=dict_row)
    db.execute(f"SET ROLE {TEST_ROLE}")
    return db


def test_validation_evidence_rejects_update_and_delete(validation_dsn):
    import psycopg

    job = _seed_job(validation_dsn)
    with _worker_connection(validation_dsn, job["tenant_id"], job["actor_id"]) as db:
        validation_id = _insert_evidence(db, job)
    with psycopg.connect(validation_dsn, autocommit=True) as db:
        with pytest.raises(psycopg.Error, match="append-only"):
            db.execute(
                "UPDATE omnis.tenant_engineering_validation SET status = 'failed' "
                "WHERE validation_id = %s",
                (validation_id,),
            )
        with pytest.raises(psycopg.Error, match="append-only"):
            db.execute(
                "DELETE FROM omnis.tenant_engineering_validation WHERE validation_id = %s",
                (validation_id,),
            )



def test_dispatch_ledger_enforces_single_use_monotonic_lifecycle(validation_dsn):
    import hashlib
    import psycopg

    job = _seed_job(validation_dsn, "dispatch-ledger")
    attempt_id = uuid4()
    manifest_payload = {"schema": "omnis-validation-manifest-v1", "attempt_id": str(attempt_id),
                "tenant_id": job["tenant_id"], "job_id": job["job_id"],
                "audience": "worker-test-01", "nonce": "not-a-real-secret-test-value",
                "proposal_sha256": job["proposal_sha256"], "patch_sha256": job["patch_sha256"]}
    manifest = {"key_id": "test-scheduler-key", "signature": "test-signature",
                "payload": manifest_payload}
    manifest_json = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
    manifest_digest = hashlib.sha256(manifest_json.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    with _worker_connection(validation_dsn, job["tenant_id"], job["actor_id"]) as db:
        dispatch_id = db.execute(
            """INSERT INTO omnis.tenant_validation_dispatch
               (tenant_id, job_id, attempt_id, worker_id, manifest_sha256, signed_manifest)
               VALUES (%s, %s, %s, 'worker-test-01', %s, %s::jsonb)
               RETURNING dispatch_id""",
            (job["tenant_id"], job["job_id"], str(attempt_id), manifest_digest, manifest_json),
        ).fetchone()[0]
        db.execute(
            """UPDATE omnis.tenant_validation_dispatch
               SET state='publishing', publishing_at=%s WHERE dispatch_id=%s""",
            (now, dispatch_id),
        )
        db.execute(
            """UPDATE omnis.tenant_validation_dispatch
               SET state='published', published_at=%s, broker_message_id='broker-msg-1'
               WHERE dispatch_id=%s""",
            (now, dispatch_id),
        )
        db.execute(
            """UPDATE omnis.tenant_validation_dispatch
               SET state='running', started_at=%s WHERE dispatch_id=%s""",
            (now, dispatch_id),
        )
        db.execute(
            """UPDATE omnis.tenant_validation_dispatch
               SET state='passed', completed_at=%s WHERE dispatch_id=%s""",
            (now, dispatch_id),
        )
        assert db.execute(
            "SELECT state FROM omnis.tenant_validation_dispatch WHERE dispatch_id=%s",
            (dispatch_id,),
        ).fetchone()[0] == "passed"


def test_dispatch_ledger_rejects_replay_and_manifest_mutation(validation_dsn):
    import psycopg

    job = _seed_job(validation_dsn, "dispatch-replay")
    attempt_id = uuid4()
    manifest_payload = {"schema": "omnis-validation-manifest-v1", "attempt_id": str(attempt_id),
                "tenant_id": job["tenant_id"], "job_id": job["job_id"],
                "audience": "worker-test-02", "proposal_sha256": job["proposal_sha256"],
                "patch_sha256": job["patch_sha256"], "nonce": "test-only-never-a-real-secret"}
    manifest = {"key_id": "test-scheduler-key", "signature": "test-signature",
                "payload": manifest_payload}
    manifest_json = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(manifest_json.encode("utf-8")).hexdigest()
    with _worker_connection(validation_dsn, job["tenant_id"], job["actor_id"]) as db:
        dispatch_id = db.execute(
            """INSERT INTO omnis.tenant_validation_dispatch
               (tenant_id, job_id, attempt_id, worker_id, manifest_sha256, signed_manifest)
               VALUES (%s, %s, %s, 'worker-test-02', %s, %s::jsonb)
               RETURNING dispatch_id""",
            (job["tenant_id"], job["job_id"], str(attempt_id), digest, manifest_json),
        ).fetchone()[0]
        with pytest.raises(psycopg.Error, match="invalid validation dispatch transition"):
            with db.transaction():
                db.execute(
                    "UPDATE omnis.tenant_validation_dispatch SET state='published' WHERE dispatch_id=%s",
                    (dispatch_id,),
                )
        with pytest.raises(psycopg.Error, match="immutable-field mutation"):
            with db.transaction():
                db.execute(
                    "UPDATE omnis.tenant_validation_dispatch SET worker_id='worker-other' WHERE dispatch_id=%s",
                    (dispatch_id,),
                )



def _dispatch_ledger(dsn: str):
    import psycopg
    from psycopg.rows import dict_row
    from omnis.postgres_validation_dispatch import PostgresValidationDispatchLedger

    def connect():
        db = psycopg.connect(dsn, row_factory=dict_row)
        db.execute(f"SET ROLE {TEST_ROLE}")
        return db

    return PostgresValidationDispatchLedger(dsn, connect_factory=connect)


def _signed_test_manifest(job: dict, attempt_id):
    return {
        "key_id": "test-scheduler-key",
        "signature": "test-signature-not-used-by-storage-adapter",
        "payload": {
            "schema": "omnis-validation-manifest-v1",
            "tenant_id": job["tenant_id"],
            "job_id": job["job_id"],
            "attempt_id": str(attempt_id),
            "audience": "worker-ledger-test",
            "nonce": "test-only-never-a-real-credential",
            "proposal_sha256": job["proposal_sha256"],
            "patch_sha256": job["patch_sha256"],
            "source_tree_sha256": "e" * 64,
        },
    }


def test_postgres_dispatch_adapter_persists_and_advances_attempt(validation_dsn):
    job = _seed_job(validation_dsn, "dispatch-adapter-happy")
    ledger = _dispatch_ledger(validation_dsn)
    attempt_id = uuid4()
    prepared = ledger.prepare(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        job_id=job["job_id"], worker_id="worker-ledger-test",
        signed_manifest=_signed_test_manifest(job, attempt_id),
    )
    assert prepared["state"] == "prepared"
    assert len(prepared["manifest_sha256"]) == 64
    assert prepared["source_tree_sha256"] == "e" * 64
    assert prepared["patch_sha256"] == job["patch_sha256"]

    publishing = ledger.begin_publish(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"], attempt_id=str(attempt_id)
    )
    assert publishing["state"] == "publishing"
    published = ledger.mark_published(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        attempt_id=str(attempt_id), broker_message_id="broker-ack-001",
    )
    assert published["state"] == "published"
    assert published["broker_message_id"] == "broker-ack-001"
    running = ledger.mark_running(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"], attempt_id=str(attempt_id)
    )
    assert running["state"] == "running"
    completed = ledger.complete(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        attempt_id=str(attempt_id), status="infrastructure_error",
        failure_code="worker_host_lost",
    )
    assert completed["state"] == "infrastructure_error"


def test_postgres_dispatch_adapter_never_republishes_attempt(validation_dsn):
    from omnis.postgres_validation_dispatch import ValidationDispatchLedgerError

    job = _seed_job(validation_dsn, "dispatch-adapter-no-replay")
    ledger = _dispatch_ledger(validation_dsn)
    attempt_id = uuid4()
    ledger.prepare(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        job_id=job["job_id"], worker_id="worker-ledger-test",
        signed_manifest=_signed_test_manifest(job, attempt_id),
    )
    ledger.begin_publish(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"], attempt_id=str(attempt_id)
    )
    with pytest.raises(ValidationDispatchLedgerError, match="transition conflict"):
        ledger.begin_publish(
            tenant_id=job["tenant_id"], principal_id=job["actor_id"], attempt_id=str(attempt_id)
        )
    abandoned = ledger.abandon(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        attempt_id=str(attempt_id), failure_code="broker_ack_unknown",
    )
    assert abandoned["state"] == "abandoned"
    with pytest.raises(ValidationDispatchLedgerError):
        ledger.mark_published(
            tenant_id=job["tenant_id"], principal_id=job["actor_id"],
            attempt_id=str(attempt_id), broker_message_id="late-ack",
        )



def test_dispatch_insert_rejects_patch_digest_mismatch(validation_dsn):
    import psycopg
    from omnis.postgres_validation_dispatch import PostgresValidationDispatchLedger

    job = _seed_job(validation_dsn, "dispatch-wrong-patch")
    ledger = _dispatch_ledger(validation_dsn)
    attempt_id = uuid4()
    manifest = _signed_test_manifest(job, attempt_id)
    manifest["payload"]["patch_sha256"] = "0" * 64
    with pytest.raises(psycopg.Error, match="patch digest"):
        ledger.prepare(
            tenant_id=job["tenant_id"], principal_id=job["actor_id"],
            job_id=job["job_id"], worker_id="worker-ledger-test",
            signed_manifest=manifest,
        )


def test_dispatch_insert_rejects_job_after_human_decision(validation_dsn):
    import psycopg
    from omnis.postgres_validation_dispatch import PostgresValidationDispatchLedger

    job = _seed_job(validation_dsn, "dispatch-decided-job")
    with _worker_connection(validation_dsn, job["tenant_id"], job["actor_id"]) as db:
        _insert_evidence(db, job)
    with psycopg.connect(validation_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s, true)", (job["tenant_id"],))
        db.execute("SELECT set_config('omnis.principal_id', %s, true)", (job["actor_id"],))
        db.execute(
            """UPDATE omnis.tenant_engineering_job
               SET status='approved', decided_by=%s, decided_at=now(),
                   decision_note='Approved after passed validation evidence'
               WHERE tenant_id=%s AND job_id=%s""",
            (job["actor_id"], job["tenant_id"], job["job_id"]),
        )
    ledger = _dispatch_ledger(validation_dsn)
    with pytest.raises(psycopg.Error, match="requires the current proposed job digest"):
        ledger.prepare(
            tenant_id=job["tenant_id"], principal_id=job["actor_id"],
            job_id=job["job_id"], worker_id="worker-ledger-test",
            signed_manifest=_signed_test_manifest(job, uuid4()),
        )



def test_database_dispatch_guard_rejects_missing_manifest_identity(validation_dsn):
    import psycopg

    job = _seed_job(validation_dsn, "dispatch-missing-claim")
    attempt_id = uuid4()
    payload = {
        "schema": "omnis-validation-manifest-v1",
        "tenant_id": job["tenant_id"],
        "job_id": job["job_id"],
        "attempt_id": str(attempt_id),
        "proposal_sha256": job["proposal_sha256"],
        "patch_sha256": job["patch_sha256"],
        "nonce": "test-only-never-a-real-secret",
        # Deliberately omit audience: NULL must not pass the SQL guard.
    }
    envelope = {"key_id": "test-key", "signature": "test-signature", "payload": payload}
    encoded = json.dumps(envelope, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    with _worker_connection(validation_dsn, job["tenant_id"], job["actor_id"]) as db:
        with pytest.raises(psycopg.Error, match="signed manifest identity"):
            with db.transaction():
                db.execute(
                    """INSERT INTO omnis.tenant_validation_dispatch
                       (tenant_id, job_id, attempt_id, worker_id, manifest_sha256, signed_manifest)
                       VALUES (%s, %s, %s, 'worker-ledger-test', %s, %s::jsonb)""",
                    (job["tenant_id"], job["job_id"], str(attempt_id), digest, encoded),
                )



def test_scheduler_cannot_finalize_signed_validation_result_states(validation_dsn):
    from omnis.postgres_validation_dispatch import ValidationDispatchLedgerError

    job = _seed_job(validation_dsn, "dispatch-result-state-boundary")
    ledger = _dispatch_ledger(validation_dsn)
    attempt_id = uuid4()
    ledger.prepare(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        job_id=job["job_id"], worker_id="worker-ledger-test",
        signed_manifest=_signed_test_manifest(job, attempt_id),
    )
    ledger.begin_publish(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"], attempt_id=str(attempt_id)
    )
    ledger.mark_published(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        attempt_id=str(attempt_id), broker_message_id="broker-result-boundary",
    )
    ledger.mark_running(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"], attempt_id=str(attempt_id)
    )
    for status in ("passed", "failed", "blocked"):
        with pytest.raises(ValidationDispatchLedgerError, match="signed evidence collector"):
            ledger.complete(
                tenant_id=job["tenant_id"], principal_id=job["actor_id"],
                attempt_id=str(attempt_id), status=status,
            )
    with pytest.raises(ValidationDispatchLedgerError, match="failure code"):
        ledger.complete(
            tenant_id=job["tenant_id"], principal_id=job["actor_id"],
            attempt_id=str(attempt_id), status="infrastructure_error",
        )



def test_database_role_boundary_blocks_scheduler_result_and_allows_collector(validation_dsn):
    import psycopg

    job = _seed_job(validation_dsn, "dispatch-role-boundary")
    attempt_id = uuid4()
    manifest = _signed_test_manifest(job, attempt_id)
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    with psycopg.connect(validation_dsn) as db:
        db.execute("SET ROLE omnis_validation_scheduler")
        db.execute("SELECT set_config('omnis.tenant_id', %s, true)", (job["tenant_id"],))
        db.execute("SELECT set_config('omnis.principal_id', %s, true)", (job["actor_id"],))
        db.execute(
            """INSERT INTO omnis.tenant_validation_dispatch
               (tenant_id, job_id, attempt_id, worker_id, manifest_sha256, signed_manifest)
               VALUES (%s, %s, %s, 'worker-ledger-test', %s, %s::jsonb)""",
            (job["tenant_id"], job["job_id"], str(attempt_id), digest, encoded),
        )
        db.execute(
            """UPDATE omnis.tenant_validation_dispatch
               SET state='publishing', publishing_at=now()
               WHERE tenant_id=%s AND attempt_id=%s""",
            (job["tenant_id"], str(attempt_id)),
        )
        db.execute(
            """UPDATE omnis.tenant_validation_dispatch
               SET state='published', published_at=now(), broker_message_id='role-boundary-ack'
               WHERE tenant_id=%s AND attempt_id=%s""",
            (job["tenant_id"], str(attempt_id)),
        )
        db.execute(
            """UPDATE omnis.tenant_validation_dispatch
               SET state='running', started_at=now()
               WHERE tenant_id=%s AND attempt_id=%s""",
            (job["tenant_id"], str(attempt_id)),
        )
        with pytest.raises(psycopg.Error, match="scheduler role cannot commit"):
            with db.transaction():
                db.execute(
                    """UPDATE omnis.tenant_validation_dispatch
                       SET state='passed', completed_at=now()
                       WHERE tenant_id=%s AND attempt_id=%s""",
                    (job["tenant_id"], str(attempt_id)),
                )
        db.commit()

    with psycopg.connect(validation_dsn) as db:
        db.execute("SET ROLE omnis_validation_collector")
        db.execute("SELECT set_config('omnis.tenant_id', %s, true)", (job["tenant_id"],))
        db.execute("SELECT set_config('omnis.principal_id', %s, true)", (job["actor_id"],))
        db.execute(
            """UPDATE omnis.tenant_validation_dispatch
               SET state='passed', completed_at=now()
               WHERE tenant_id=%s AND attempt_id=%s AND state='running'""",
            (job["tenant_id"], str(attempt_id)),
        )
        state = db.execute(
            "SELECT state FROM omnis.tenant_validation_dispatch WHERE tenant_id=%s AND attempt_id=%s",
            (job["tenant_id"], str(attempt_id)),
        ).fetchone()[0]
        assert state == "passed"


def _queue_adapter(dsn: str, job: dict):
    import psycopg
    from psycopg.rows import dict_row
    from omnis.postgres_validation_queue import PostgresValidationQueue

    def connect():
        db = psycopg.connect(dsn, row_factory=dict_row)
        db.execute("SET ROLE omnis_validation_scheduler")
        return db

    return PostgresValidationQueue(
        dsn, tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        connect_factory=connect,
    )


def test_postgres_queue_publishes_claims_and_reaps_expired_running_attempt(validation_dsn):
    import psycopg
    from omnis.validation_dispatch_publisher import MESSAGE_SCHEMA

    job = _seed_job(validation_dsn, "queue-expired-claim-" + uuid4().hex)
    attempt_id = uuid4()
    worker_id = "worker-ledger-test"
    ledger = _dispatch_ledger(validation_dsn)
    prepared = ledger.prepare(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        job_id=job["job_id"], worker_id=worker_id,
        signed_manifest=_signed_test_manifest(job, attempt_id),
    )
    queue = _queue_adapter(validation_dsn, job)
    message = {
        "schema": MESSAGE_SCHEMA,
        "tenant_id": job["tenant_id"],
        "job_id": job["job_id"],
        "attempt_id": str(attempt_id),
        "worker_id": worker_id,
        "manifest_sha256": prepared["manifest_sha256"],
    }

    ledger.begin_publish(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        attempt_id=str(attempt_id),
    )
    queue_id = queue.publish(message, idempotency_key=str(attempt_id))
    ledger.mark_published(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        attempt_id=str(attempt_id), broker_message_id=queue_id,
    )
    deliveries = queue.receive(worker_id=worker_id, consumer_id="ci-consumer", lease_seconds=5)
    assert len(deliveries) == 1
    assert deliveries[0]["queue_id"] == queue_id
    renewed_expiry = queue.renew(
        queue_id=queue_id, lease_token=deliveries[0]["lease_token"],
        consumer_id="ci-consumer", lease_seconds=30,
    )
    assert renewed_expiry > deliveries[0]["lease_expires_at"]

    claimed = ledger.claim_for_worker(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        worker_id=worker_id, job_id=job["job_id"], attempt_id=str(attempt_id),
        manifest_sha256=prepared["manifest_sha256"],
    )
    assert claimed["state"] == "running"

    with psycopg.connect(validation_dsn) as db:
        db.execute(
            """UPDATE omnis.tenant_validation_dispatch_queue
               SET lease_expires_at=now() - interval '1 second'
               WHERE tenant_id=%s AND queue_id=%s""",
            (job["tenant_id"], queue_id),
        )

    reaped = queue.reap_expired_leases(limit=10)
    assert reaped == [{"queue_id": queue_id, "attempt_id": str(attempt_id)}]
    with psycopg.connect(validation_dsn) as db:
        dispatch_state = db.execute(
            """SELECT state, failure_code FROM omnis.tenant_validation_dispatch
               WHERE tenant_id=%s AND attempt_id=%s""",
            (job["tenant_id"], str(attempt_id)),
        ).fetchone()
        queue_state = db.execute(
            """SELECT acked_at, lease_token FROM omnis.tenant_validation_dispatch_queue
               WHERE tenant_id=%s AND queue_id=%s""",
            (job["tenant_id"], queue_id),
        ).fetchone()
    assert dispatch_state == ("infrastructure_error", "worker_lease_expired")
    assert queue_state[0] is not None
    assert queue_state[1] is None
    assert queue.receive(worker_id=worker_id, consumer_id="ci-consumer") == []

    from omnis.postgres_validation_dispatch import ValidationDispatchLedgerError
    with pytest.raises(ValidationDispatchLedgerError, match="unavailable"):
        ledger.claim_for_worker(
            tenant_id=job["tenant_id"], principal_id=job["actor_id"],
            worker_id=worker_id, job_id=job["job_id"], attempt_id=str(attempt_id),
            manifest_sha256=prepared["manifest_sha256"],
        )


def test_postgres_queue_reaper_preserves_already_committed_terminal_state(validation_dsn):
    import psycopg
    from omnis.validation_dispatch_publisher import MESSAGE_SCHEMA

    job = _seed_job(validation_dsn, "queue-terminal-claim-" + uuid4().hex)
    attempt_id = uuid4()
    worker_id = "worker-ledger-test"
    ledger = _dispatch_ledger(validation_dsn)
    prepared = ledger.prepare(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        job_id=job["job_id"], worker_id=worker_id,
        signed_manifest=_signed_test_manifest(job, attempt_id),
    )
    queue = _queue_adapter(validation_dsn, job)
    message = {
        "schema": MESSAGE_SCHEMA,
        "tenant_id": job["tenant_id"],
        "job_id": job["job_id"],
        "attempt_id": str(attempt_id),
        "worker_id": worker_id,
        "manifest_sha256": prepared["manifest_sha256"],
    }
    ledger.begin_publish(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        attempt_id=str(attempt_id),
    )
    queue_id = queue.publish(message, idempotency_key=str(attempt_id))
    ledger.mark_published(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        attempt_id=str(attempt_id), broker_message_id=queue_id,
    )
    queue.receive(worker_id=worker_id, consumer_id="ci-consumer", lease_seconds=5)
    ledger.claim_for_worker(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        worker_id=worker_id, job_id=job["job_id"], attempt_id=str(attempt_id),
        manifest_sha256=prepared["manifest_sha256"],
    )
    ledger.complete(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        attempt_id=str(attempt_id), status="infrastructure_error",
        failure_code="runner_result_committed",
    )
    with psycopg.connect(validation_dsn) as db:
        db.execute(
            """UPDATE omnis.tenant_validation_dispatch_queue
               SET lease_expires_at=now() - interval '1 second'
               WHERE tenant_id=%s AND queue_id=%s""",
            (job["tenant_id"], queue_id),
        )

    assert queue.reap_expired_leases(limit=10) == [
        {"queue_id": queue_id, "attempt_id": str(attempt_id)}
    ]
    with psycopg.connect(validation_dsn) as db:
        state = db.execute(
            """SELECT state, failure_code FROM omnis.tenant_validation_dispatch
               WHERE tenant_id=%s AND attempt_id=%s""",
            (job["tenant_id"], str(attempt_id)),
        ).fetchone()
    assert state == ("infrastructure_error", "runner_result_committed")


def _scheduler_connection_factory(dsn: str):
    import psycopg
    from psycopg.rows import dict_row

    def connect():
        db = psycopg.connect(dsn, row_factory=dict_row)
        db.execute("SET ROLE omnis_validation_scheduler")
        return db

    return connect


def test_postgres_scheduler_consumes_nonce_before_publishing_and_claiming(validation_dsn):
    import psycopg
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from omnis.postgres_validation_dispatch import PostgresValidationDispatchLedger
    from omnis.postgres_validation_nonce import PostgresValidationNonceRegistry
    from omnis.signed_validation_scheduler import ValidationDispatchIssuer
    from omnis.validation_dispatch_orchestrator import ValidationDispatchOrchestrator
    from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
    from omnis.validation_scheduler_runtime import TenantScopedValidationDispatchPublisher

    job = _seed_job(validation_dsn, "scheduler-runtime-" + uuid4().hex)
    scheduler_key = Ed25519PrivateKey.generate()
    worker_key = Ed25519PrivateKey.generate()
    worker_id = "worker-ledger-test"
    worker_key_id = key_id_for_public_key(public_key_bytes(worker_key))
    profile = {
        "profile_version": "1.0.0",
        "image_digest": "sha256:" + "a" * 64,
        "command_sha256": hashlib.sha256(b"fixed-command").hexdigest(),
    }
    connect = _scheduler_connection_factory(validation_dsn)
    nonce_registry = PostgresValidationNonceRegistry(validation_dsn, connect_factory=connect)
    ledger = PostgresValidationDispatchLedger(validation_dsn, connect_factory=connect)
    issuer = ValidationDispatchIssuer(
        scheduler_private_key=scheduler_key,
        nonce_registry=nonce_registry,
        allowed_profiles={"python-ci": profile},
        allowed_repositories={"example/project"},
        trusted_worker_ids={worker_key_id: worker_id},
        nonce_principal_id=job["actor_id"],
    )
    publisher = TenantScopedValidationDispatchPublisher(
        ledger=ledger, dsn=validation_dsn, connect_factory=connect,
    )
    orchestrator = ValidationDispatchOrchestrator(
        issuer=issuer, ledger=ledger, publisher=publisher,
    )

    result = orchestrator.dispatch(
        tenant_id=job["tenant_id"],
        principal_id=job["actor_id"],
        job_id=job["job_id"],
        worker_id=worker_id,
        repository="example/project",
        base_commit_sha="b" * 40,
        proposal_sha256=job["proposal_sha256"],
        patch_sha256=job["patch_sha256"],
        source_tree_sha256="e" * 64,
        profile_id="python-ci",
    )
    assert result["state"] == "published"
    assert result["worker_id"] == worker_id

    with psycopg.connect(validation_dsn) as db:
        nonce = db.execute(
            """SELECT consumed_at, audience, expires_at
               FROM omnis.tenant_validation_nonce
               WHERE tenant_id=%s AND attempt_id=%s""",
            (job["tenant_id"], result["attempt_id"]),
        ).fetchone()
        queued = db.execute(
            """SELECT message_json, acked_at
               FROM omnis.tenant_validation_dispatch_queue
               WHERE tenant_id=%s AND attempt_id=%s""",
            (job["tenant_id"], result["attempt_id"]),
        ).fetchone()
    assert nonce[0] is not None
    assert nonce[1] == worker_id
    assert queued[0]["attempt_id"] == result["attempt_id"]
    assert queued[0]["manifest_sha256"] == result["manifest_sha256"]
    assert queued[1] is None

    queue = _queue_adapter(validation_dsn, job)
    deliveries = queue.receive(worker_id=worker_id, consumer_id="scheduler-ci", lease_seconds=5)
    assert len(deliveries) == 1
    assert deliveries[0]["message"]["attempt_id"] == result["attempt_id"]
    claimed = ledger.claim_for_worker(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        worker_id=worker_id, job_id=job["job_id"],
        attempt_id=result["attempt_id"],
        manifest_sha256=result["manifest_sha256"],
    )
    assert claimed["state"] == "running"
    renewed = queue.renew(
        queue_id=deliveries[0]["queue_id"],
        lease_token=deliveries[0]["lease_token"],
        consumer_id="scheduler-ci", lease_seconds=30,
    )
    assert renewed > deliveries[0]["lease_expires_at"]
    from omnis.postgres_validation_queue import ValidationQueueError
    with pytest.raises(ValidationQueueError, match="stale"):
        queue.release(
            queue_id=deliveries[0]["queue_id"],
            lease_token=deliveries[0]["lease_token"],
            consumer_id="scheduler-ci",
        )
    with pytest.raises(ValidationQueueError, match="stale"):
        queue.acknowledge(
            queue_id=deliveries[0]["queue_id"],
            lease_token=deliveries[0]["lease_token"],
            consumer_id="scheduler-ci",
        )
    with psycopg.connect(validation_dsn, autocommit=True) as db:
        with pytest.raises(psycopg.errors.RaiseException, match="terminal dispatch state"):
            db.execute(
                """UPDATE omnis.tenant_validation_dispatch_queue
                   SET acked_at=now(), lease_owner=NULL, lease_token=NULL,
                       lease_expires_at=NULL
                   WHERE tenant_id=%s AND queue_id=%s""",
                (job["tenant_id"], deliveries[0]["queue_id"]),
            )
    ledger.complete(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        attempt_id=result["attempt_id"], status="infrastructure_error",
        failure_code="ci_terminal_before_ack",
    )
    queue.acknowledge(
        queue_id=deliveries[0]["queue_id"],
        lease_token=deliveries[0]["lease_token"],
        consumer_id="scheduler-ci",
    )


def test_postgres_scheduler_service_stages_persisted_proposal_and_artifact(validation_dsn, tmp_path):
    import io
    import psycopg
    import tarfile
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from omnis.engineering_jobs import EngineeringJobStore
    from omnis.postgres_validation_dispatch import PostgresValidationDispatchLedger
    from omnis.postgres_validation_nonce import PostgresValidationNonceRegistry
    from omnis.repository_intake import ValidationRepositorySnapshotIntake
    from omnis.signed_validation_scheduler import ValidationDispatchIssuer
    from omnis.validation_artifacts import FilesystemValidationArtifactStore
    from omnis.validation_dispatch_orchestrator import ValidationDispatchOrchestrator
    from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
    from omnis.validation_scheduler_runtime import TenantScopedValidationDispatchPublisher
    from omnis.validation_scheduler_service import ValidationSchedulerService

    job = _seed_job(validation_dsn, "scheduler-service-" + uuid4().hex)
    worker_id = "worker-ledger-test"
    scheduler_key = Ed25519PrivateKey.generate()
    worker_key = Ed25519PrivateKey.generate()
    worker_key_id = key_id_for_public_key(public_key_bytes(worker_key))
    profile = {
        "profile_version": "1.0.0",
        "image_digest": "sha256:" + "a" * 64,
        "command_sha256": hashlib.sha256(b"fixed-command").hexdigest(),
    }

    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
        root = tarfile.TarInfo("example-project-root/")
        root.type = tarfile.DIRTYPE
        archive.addfile(root)
        source = b"print('base')\n"
        file_info = tarfile.TarInfo("example-project-root/example.py")
        file_info.size = len(source)
        archive.addfile(file_info, io.BytesIO(source))
    archive_bytes = archive_buffer.getvalue()

    class ArchiveProvider:
        def resolve_commit(self, repository, base_ref):
            assert repository == "example/project"
            assert base_ref == "main"
            return "b" * 40

        def download_archive(self, repository, commit_sha):
            assert repository == "example/project"
            assert commit_sha == "b" * 40
            return archive_bytes

    connect = _scheduler_connection_factory(validation_dsn)
    ledger = PostgresValidationDispatchLedger(validation_dsn, connect_factory=connect)
    issuer = ValidationDispatchIssuer(
        scheduler_private_key=scheduler_key,
        nonce_registry=PostgresValidationNonceRegistry(validation_dsn, connect_factory=connect),
        allowed_profiles={"python-ci": profile},
        allowed_repositories={"example/project"},
        trusted_worker_ids={worker_key_id: worker_id},
        nonce_principal_id=job["actor_id"],
    )
    publisher = TenantScopedValidationDispatchPublisher(
        ledger=ledger, dsn=validation_dsn, connect_factory=connect,
    )
    orchestrator = ValidationDispatchOrchestrator(
        issuer=issuer, ledger=ledger, publisher=publisher,
    )
    artifacts = FilesystemValidationArtifactStore(tmp_path / "private-artifacts")
    scheduler = ValidationSchedulerService(
        job_store=EngineeringJobStore(validation_dsn, connect_factory=connect),
        repository_intake=ValidationRepositorySnapshotIntake(
            provider=ArchiveProvider(), allowed_repositories={"example/project"},
        ),
        artifact_store=artifacts,
        orchestrator=orchestrator,
    )

    result = scheduler.dispatch_job(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        job_id=job["job_id"], worker_id=worker_id, profile_id="python-ci",
    )
    assert result["state"] == "published"
    assert result["base_commit_sha"] == "b" * 40
    assert result["artifact_id"] == result["attempt_id"]
    artifact = scheduler.get_artifact(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        attempt_id=result["attempt_id"],
    )
    assert artifact.patch_sha256 == job["patch_sha256"]
    assert artifact.source_tree_sha256 == result["source_tree_sha256"]
    assert artifact.patch.startswith("diff --git a/example.py")

    with psycopg.connect(validation_dsn) as db:
        dispatch = db.execute(
            """SELECT state, manifest_sha256 FROM omnis.tenant_validation_dispatch
               WHERE tenant_id=%s AND attempt_id=%s""",
            (job["tenant_id"], result["attempt_id"]),
        ).fetchone()
        nonce = db.execute(
            """SELECT consumed_at FROM omnis.tenant_validation_nonce
               WHERE tenant_id=%s AND attempt_id=%s""",
            (job["tenant_id"], result["attempt_id"]),
        ).fetchone()
        queue_row = db.execute(
            """SELECT message_json FROM omnis.tenant_validation_dispatch_queue
               WHERE tenant_id=%s AND attempt_id=%s""",
            (job["tenant_id"], result["attempt_id"]),
        ).fetchone()
    assert dispatch == ("published", result["manifest_sha256"])
    assert nonce[0] is not None
    assert queue_row[0]["manifest_sha256"] == result["manifest_sha256"]
    ledger.abandon(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        attempt_id=result["attempt_id"], failure_code="ci_artifact_cleanup",
    )
    scheduler.delete_artifact(
        tenant_id=job["tenant_id"], principal_id=job["actor_id"],
        attempt_id=result["attempt_id"],
    )


def test_engineering_job_store_requires_latest_passed_evidence_before_approval(validation_dsn):
    from omnis.engineering_jobs import EngineeringJobError, EngineeringJobStore

    job = _seed_job(validation_dsn, "application-approval-gate")

    class AuditStub:
        def record_in_transaction(self, db, event, payload, *, actor):
            assert event == "tenant.engineering_job.approved"
            assert payload["proposal_sha256"] == job["proposal_sha256"]
            assert actor == job["actor_id"]

    store = EngineeringJobStore(validation_dsn, connect_factory=lambda: _runtime_dict_connection(validation_dsn))
    with pytest.raises(EngineeringJobError, match="approval requires passed validation evidence"):
        store.decide(
            job["tenant_id"], job["actor_id"], job["job_id"],
            "approved", "Approve only after passing evidence", AuditStub(),
        )

    with _worker_connection(validation_dsn, job["tenant_id"], job["actor_id"]) as db:
        _insert_evidence(db, job)

    decided = store.decide(
        job["tenant_id"], job["actor_id"], job["job_id"],
        "approved", "Approve only after passing evidence", AuditStub(),
    )
    assert decided["status"] == "approved"


def test_approval_is_blocked_while_validation_dispatch_is_active(validation_dsn):
    from omnis.engineering_jobs import EngineeringJobError, EngineeringJobStore

    job = _seed_job(validation_dsn, "approval-active-dispatch")
    with _worker_connection(validation_dsn, job["tenant_id"], job["actor_id"]) as db:
        _insert_evidence(db, job)

    attempt_id = uuid4()
    ledger = _dispatch_ledger(validation_dsn)
    ledger.prepare(
        tenant_id=job["tenant_id"],
        principal_id=job["actor_id"],
        job_id=job["job_id"],
        worker_id="worker-ledger-test",
        signed_manifest=_signed_test_manifest(job, attempt_id),
    )
    store = EngineeringJobStore(validation_dsn, connect_factory=lambda: _runtime_dict_connection(validation_dsn))

    class AuditStub:
        def record_in_transaction(self, db, event, payload, *, actor):
            pass

    with pytest.raises(EngineeringJobError, match="validation dispatch is active"):
        store.decide(
            job["tenant_id"], job["actor_id"], job["job_id"],
            "approved", "Approve after the active validation completes", AuditStub(),
        )

    ledger.abandon(
        tenant_id=job["tenant_id"],
        principal_id=job["actor_id"],
        attempt_id=str(attempt_id),
        failure_code="test_dispatch_cleanup",
    )
    decided = store.decide(
        job["tenant_id"], job["actor_id"], job["job_id"],
        "approved", "Approve after the active validation completes", AuditStub(),
    )
    assert decided["status"] == "approved"


def test_postgres16_queue_consumer_claims_executes_collects_and_acknowledges(validation_dsn, tmp_path):
    """Real PostgreSQL 16 queue + consumer + signed result collector E2E."""
    import hashlib
    import psycopg
    from psycopg.rows import dict_row
    from types import SimpleNamespace
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from omnis.postgres_audit import PostgresAuditLog
    from omnis.postgres_validation_dispatch import PostgresValidationDispatchLedger
    from omnis.postgres_validation_evidence import PostgresValidationEvidenceCollector
    from omnis.postgres_validation_nonce import PostgresValidationNonceRegistry
    from omnis.postgres_validation_queue import PostgresValidationQueue
    from omnis.signed_validation_worker import SignedValidationWorker, command_vector_sha256
    from omnis.validation_artifacts import FilesystemValidationArtifactStore
    from omnis.validation_dispatch_claim import ValidationDispatchClaimService
    from omnis.validation_dispatch_orchestrator import ValidationDispatchOrchestrator
    from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
    from omnis.validation_queue_consumer import ValidationQueueConsumer
    from omnis.validation_scheduler_runtime import TenantScopedValidationDispatchPublisher
    from omnis.validation_worker import ValidationPolicy

    job = _seed_job(validation_dsn, "queue-consumer-e2e-" + uuid4().hex)
    worker_id = "worker-postgres-e2e"
    commands = (("python", "-m", "pytest", "-q"),)
    image_digest = "sha256:" + "a" * 64
    policy = ValidationPolicy(
        "python-ci",
        "ghcr.io/example/omnis-validator@" + image_digest,
        commands,
    )
    profile = {
        "profile_version": "1.0.0",
        "image_digest": image_digest,
        "command_sha256": command_vector_sha256(policy),
    }
    scheduler_key = Ed25519PrivateKey.generate()
    worker_key = Ed25519PrivateKey.generate()
    scheduler_public = public_key_bytes(scheduler_key)
    worker_public = public_key_bytes(worker_key)
    scheduler_key_id = key_id_for_public_key(scheduler_public)
    worker_key_id = key_id_for_public_key(worker_public)

    scheduler_connect = _scheduler_connection_factory(validation_dsn)
    ledger = PostgresValidationDispatchLedger(
        validation_dsn, connect_factory=scheduler_connect
    )
    issuer = ValidationDispatchIssuer(
        scheduler_private_key=scheduler_key,
        nonce_registry=PostgresValidationNonceRegistry(
            validation_dsn, connect_factory=scheduler_connect
        ),
        allowed_profiles={"python-ci": profile},
        allowed_repositories={"example/project"},
        trusted_worker_ids={worker_key_id: worker_id},
        nonce_principal_id=job["actor_id"],
    )
    publisher = TenantScopedValidationDispatchPublisher(
        ledger=ledger,
        dsn=validation_dsn,
        connect_factory=scheduler_connect,
    )
    orchestrator = ValidationDispatchOrchestrator(
        issuer=issuer, ledger=ledger, publisher=publisher
    )

    patch = "diff --git a/example.py b/example.py\\n+print('validated')\\n"
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "example.py").write_text("print('base')\\n", encoding="utf-8")
    from omnis.validation_worker import DockerValidationRunner
    source_digest = DockerValidationRunner._snapshot_digest(snapshot)
    patch_digest = hashlib.sha256(patch.encode("utf-8")).hexdigest()
    assert patch_digest == job["patch_sha256"]

    artifacts = FilesystemValidationArtifactStore(tmp_path / "private-artifacts")
    dispatch = orchestrator.dispatch(
        tenant_id=job["tenant_id"],
        principal_id=job["actor_id"],
        job_id=job["job_id"],
        worker_id=worker_id,
        repository="example/project",
        base_commit_sha="b" * 40,
        proposal_sha256=job["proposal_sha256"],
        patch_sha256=patch_digest,
        source_tree_sha256=source_digest,
        profile_id="python-ci",
    )
    artifacts.put(
        attempt_id=dispatch["attempt_id"],
        snapshot_path=snapshot,
        patch=patch,
        expected_source_tree_sha256=source_digest,
        expected_patch_sha256=patch_digest,
    )

    def consumer_connect():
        db = psycopg.connect(validation_dsn, row_factory=dict_row)
        db.execute("SET ROLE omnis_validation_queue_consumer")
        return db

    queue = PostgresValidationQueue(
        validation_dsn,
        tenant_id=job["tenant_id"],
        principal_id=job["actor_id"],
        connect_factory=consumer_connect,
    )
    claim_service = ValidationDispatchClaimService(
        ledger=ledger, control_plane_principal_id=job["actor_id"]
    )

    class FakeRunner:
        def run(self, repository_snapshot, patch_text, selected_policy, *,
                expected_patch_sha256=None, expected_source_tree_sha256=None):
            assert patch_text == patch
            assert selected_policy == policy
            assert expected_patch_sha256 == patch_digest
            assert expected_source_tree_sha256 == source_digest
            now = datetime.now(timezone.utc).isoformat()
            stdout = "validation passed"
            stderr = ""
            return SimpleNamespace(
                status="passed",
                exit_code=0,
                patch_sha256=patch_digest,
                started_at=now,
                completed_at=now,
                report={
                    "base_snapshot_sha256": source_digest,
                    "stdout": stdout,
                    "stderr": stderr,
                    "stdout_sha256": hashlib.sha256(stdout.encode()).hexdigest(),
                    "stderr_sha256": hashlib.sha256(b"").hexdigest(),
                },
            )

    signed_worker = SignedValidationWorker(
        runner=FakeRunner(),
        worker_id=worker_id,
        worker_private_key=worker_key,
        trusted_scheduler_keys={scheduler_key_id: scheduler_public},
        expected_audience=worker_id,
        allowed_profiles={"python-ci": profile},
    )

    def collector_connect():
        db = psycopg.connect(validation_dsn, row_factory=dict_row)
        db.execute("SET ROLE omnis_validation_collector")
        return db

    collector = PostgresValidationEvidenceCollector(
        validation_dsn,
        trusted_scheduler_keys={scheduler_key_id: scheduler_public},
        trusted_worker_keys={worker_key_id: worker_public},
        trusted_worker_ids={worker_key_id: worker_id},
        allowed_profiles={"python-ci": profile},
        expected_audience=worker_id,
        collector_principal_id=job["actor_id"],
        connect_factory=collector_connect,
    )
    audit = PostgresAuditLog(
        validation_dsn,
        actor="omnis-validation-result-collector",
        connect_factory=collector_connect,
    )

    def claim_transport(message, token):
        assert token == "attempt-bound-claim-token"
        return claim_service.claim(
            queue_message=message,
            authenticated_worker_id=worker_id,
        )

    def result_transport(envelope, token):
        assert token == "attempt-bound-result-token"
        return collector.record_verified_result(
            manifest_document=envelope["manifest_document"],
            result_document=envelope["result_document"],
            tenant_id=envelope["tenant_id"],
            job_id=envelope["job_id"],
            audit_log=audit,
        )

    consumer = ValidationQueueConsumer(
        queue=queue,
        artifact_store=artifacts,
        signed_worker=signed_worker,
        worker_id=worker_id,
        consumer_id="consumer-postgres-e2e",
        policy_resolver=lambda profile_id: policy if profile_id == "python-ci" else None,
        claim_transport=claim_transport,
        result_transport=result_transport,
        claim_credential=lambda attempt_id: "attempt-bound-claim-token",
        result_credential=lambda attempt_id: "attempt-bound-result-token",
        lease_seconds=30,
        renewal_interval_seconds=10,
    )

    outcome = consumer.run_once()[0]
    assert outcome.state == "acknowledged"
    assert outcome.attempt_id == dispatch["attempt_id"]

    with psycopg.connect(validation_dsn) as db:
        dispatch_state = db.execute(
            """SELECT state FROM omnis.tenant_validation_dispatch
               WHERE tenant_id=%s AND attempt_id=%s""",
            (job["tenant_id"], dispatch["attempt_id"]),
        ).fetchone()[0]
        queue_row = db.execute(
            """SELECT acked_at, lease_token FROM omnis.tenant_validation_dispatch_queue
               WHERE tenant_id=%s AND attempt_id=%s""",
            (job["tenant_id"], dispatch["attempt_id"]),
        ).fetchone()
        evidence_count = db.execute(
            """SELECT count(*) FROM omnis.tenant_engineering_validation
               WHERE tenant_id=%s AND job_id=%s AND status='passed'""",
            (job["tenant_id"], job["job_id"]),
        ).fetchone()[0]
        audit_count = db.execute(
            """SELECT count(*) FROM omnis.audit_event
               WHERE event_type='tenant.engineering.validation.verified'
                 AND payload->>'attempt_id'=%s""",
            (dispatch["attempt_id"],),
        ).fetchone()[0]

    assert dispatch_state == "passed"
    assert queue_row[0] is not None
    assert queue_row[1] is None
    assert evidence_count == 1
    assert audit_count >= 1
    assert not (artifacts.root / dispatch["attempt_id"]).exists()


def test_validation_consumer_and_collector_database_roles_are_least_privilege(validation_dsn):
    import psycopg

    with psycopg.connect(validation_dsn) as db:
        consumer = db.execute(
            """SELECT
                 has_table_privilege('omnis_validation_queue_consumer',
                   'omnis.tenant_validation_dispatch', 'SELECT'),
                 has_table_privilege('omnis_validation_queue_consumer',
                   'omnis.tenant_validation_dispatch', 'UPDATE'),
                 has_table_privilege('omnis_validation_queue_consumer',
                   'omnis.tenant_validation_dispatch_queue', 'INSERT'),
                 has_column_privilege('omnis_validation_queue_consumer',
                   'omnis.tenant_validation_dispatch_queue', 'lease_token', 'UPDATE'),
                 has_column_privilege('omnis_validation_queue_consumer',
                   'omnis.tenant_validation_dispatch_queue', 'message_json', 'UPDATE')
            """
        ).fetchone()
        collector = db.execute(
            """SELECT
                 has_table_privilege('omnis_validation_collector',
                   'omnis.tenant_engineering_validation', 'INSERT'),
                 has_table_privilege('omnis_validation_collector',
                   'omnis.tenant_engineering_validation', 'UPDATE'),
                 has_column_privilege('omnis_validation_collector',
                   'omnis.tenant_validation_dispatch', 'state', 'UPDATE'),
                 has_column_privilege('omnis_validation_collector',
                   'omnis.tenant_validation_dispatch', 'worker_id', 'UPDATE'),
                 has_table_privilege('omnis_validation_collector',
                   'omnis.audit_event', 'INSERT'),
                 has_table_privilege('omnis_validation_collector',
                   'omnis.audit_event', 'DELETE')
            """
        ).fetchone()

    assert consumer == (True, False, False, True, False)
    assert collector == (True, False, True, False, True, False)
