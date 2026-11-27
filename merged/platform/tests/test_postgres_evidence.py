"""Live PostgreSQL evidence-ledger integration tests.

Set OMNIS_TEST_DATABASE_URL to a disposable PostgreSQL database. Migrations are
applied by this fixture; never point this variable at a production database.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

DSN = os.environ.get("OMNIS_TEST_DATABASE_URL", "").strip()


def _apply_migration(db, migration_dir: Path, name: str) -> None:
    """Run migration 004's concurrent index build as a separate autocommit statement."""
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
def postgres_dsn():
    if not DSN:
        pytest.skip("OMNIS_TEST_DATABASE_URL is not configured")
    psycopg = pytest.importorskip("psycopg")
    migration_dir = Path(__file__).resolve().parents[1] / "migrations"
    migrations = (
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
    "028_validation_consumer_role_authority.sql",
    "029_ack_orphaned_terminal_queue_rows.sql",
    )
    with psycopg.connect(DSN, autocommit=True) as db:
        for name in migrations:
            _apply_migration(db, migration_dir, name)
    return DSN


def _ledger(dsn: str):
    from omnis.postgres_audit import PostgresAuditLog
    from omnis.postgres_evidence import PostgresEvidenceLedger
    return PostgresEvidenceLedger(dsn, audit_log=PostgresAuditLog(dsn))


def _record(marker: str) -> dict:
    return {
        "source_uri": f"https://example.org/evidence/{marker}",
        "content_sha256": "a" * 64,
        "acquired_at": "2026-11-22T10:00:00Z",
        "acquisition_method": "integration-test-fetch",
        "license": "unknown",
        "submitted_by": marker,
    }


def test_postgres_append_list_and_verify(postgres_dsn):
    from omnis.postgres_evidence import PostgresEvidenceLedger

    ledger = _ledger(postgres_dsn)
    marker = "pg-" + uuid4().hex
    appended = ledger.append(_record(marker))
    listed = ledger.list(limit=10, before=appended["sequence"] + 1)
    match = next(item for item in listed if item["sequence"] == appended["sequence"])
    assert match["submitted_by"] == marker
    assert match["acquired_at"] == "2026-11-22T10:00:00Z"
    assert match["record_hash"] == appended["record_hash"]
    verified = ledger.verify()
    assert verified["valid"] is True
    assert verified["checked"] >= 1


def test_postgres_serializes_concurrent_appends(postgres_dsn):
    from omnis.postgres_evidence import PostgresEvidenceLedger

    marker = "concurrent-" + uuid4().hex

    def append(index: int):
        return _ledger(postgres_dsn).append(_record(f"{marker}-{index}"))

    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(append, range(4)))
    assert len({row["sequence"] for row in rows}) == 4
    assert PostgresEvidenceLedger(postgres_dsn).verify()["valid"] is True


def test_postgres_ledger_rejects_update_delete_and_truncate(postgres_dsn):
    import psycopg
    from omnis.postgres_evidence import PostgresEvidenceLedger

    ledger = _ledger(postgres_dsn)
    row = ledger.append(_record("immutable-" + uuid4().hex))
    for statement in (
        "UPDATE omnis.evidence SET submitted_by = 'tampered' WHERE sequence = %s",
        "DELETE FROM omnis.evidence WHERE sequence = %s",
        "TRUNCATE omnis.evidence",
    ):
        with pytest.raises(psycopg.Error):
            with psycopg.connect(postgres_dsn) as db:
                if "%s" in statement:
                    db.execute(statement, (row["sequence"],))
                else:
                    db.execute(statement)


def test_evidence_and_audit_commit_atomically(postgres_dsn):
    import psycopg
    from omnis.postgres_audit import PostgresAuditLog
    from omnis.postgres_evidence import PostgresEvidenceLedger

    ledger = PostgresEvidenceLedger(postgres_dsn)
    audit = PostgresAuditLog(postgres_dsn, actor="atomic-test")
    marker = "atomic-" + uuid4().hex
    with psycopg.connect(postgres_dsn) as db:
        before_evidence = db.execute("SELECT count(*) FROM omnis.evidence").fetchone()[0]
        before_audit = db.execute("SELECT count(*) FROM omnis.audit_event").fetchone()[0]

    class FailingAudit:
        def record_in_transaction(self, db, kind, payload):
            raise RuntimeError("simulated audit failure")

    with pytest.raises(RuntimeError, match="simulated audit failure"):
        ledger.append_with_audit(_record(marker), FailingAudit())
    with psycopg.connect(postgres_dsn) as db:
        after_failure_evidence = db.execute("SELECT count(*) FROM omnis.evidence").fetchone()[0]
        after_failure_audit = db.execute("SELECT count(*) FROM omnis.audit_event").fetchone()[0]
    assert after_failure_evidence == before_evidence
    assert after_failure_audit == before_audit

    appended = ledger.append_with_audit(_record(marker), audit)
    assert appended["submitted_by"] == marker
    with psycopg.connect(postgres_dsn) as db:
        paired_events = db.execute(
            """SELECT count(*) FROM omnis.audit_event
               WHERE event_type = 'evidence.append'
                 AND payload->>'sequence' = %s
                 AND payload->>'record_hash' = %s""",
            (str(appended["sequence"]), appended["record_hash"]),
        ).fetchone()[0]
    assert paired_events == 1
    assert audit.verify() is True


def test_postgres_evidence_idempotency(postgres_dsn):
    from omnis.evidence import EvidenceValidationError
    from omnis.postgres_evidence import PostgresEvidenceLedger

    ledger = _ledger(postgres_dsn)
    key = "retry-" + uuid4().hex
    first = ledger.append({**_record("idempotent"), "idempotency_key": key})
    retry = ledger.append({**_record("idempotent"), "idempotency_key": key})
    assert retry["sequence"] == first["sequence"]
    assert retry["record_hash"] == first["record_hash"]
    with pytest.raises(EvidenceValidationError, match="different evidence record"):
        ledger.append({**_record("different"), "idempotency_key": key})


def test_postgres_accepts_uppercase_http_scheme(postgres_dsn):
    from omnis.postgres_evidence import PostgresEvidenceLedger

    record = _record("uppercase-" + uuid4().hex)
    record["source_uri"] = record["source_uri"].replace("https://", "HTTPS://", 1)
    appended = _ledger(postgres_dsn).append(record)
    assert appended["source_uri"].startswith("HTTPS://")


def test_evidence_validation_rejects_nul_characters():
    from omnis.evidence import EvidenceValidationError, _validate

    record = _record("nul-" + uuid4().hex)
    record["submitted_by"] = "bad\x00value"
    with pytest.raises(EvidenceValidationError, match="NUL"):
        _validate(record)


def test_postgres_verification_detects_denormalized_column_mismatch(postgres_dsn):
    import hashlib
    import json
    import psycopg
    from psycopg.rows import dict_row
    from datetime import datetime
    from omnis.evidence import _canonical, _validate
    from omnis.postgres_evidence import PostgresEvidenceLedger

    clean = _validate(_record("column-mismatch-" + uuid4().hex))

    class TransactionView:
        """Share the test transaction without allowing the adapter to commit it."""

        def __init__(self, connection):
            self.connection = connection

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def __getattr__(self, name):
            return getattr(self.connection, name)

    with psycopg.connect(postgres_dsn, row_factory=dict_row) as db:
        previous = db.execute(
            "SELECT record_hash FROM omnis.evidence ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        previous_hash = previous["record_hash"] if previous else "0" * 64
        digest = hashlib.sha256(_canonical({"record": clean, "previous_hash": previous_hash})).hexdigest()
        db.execute(
            """INSERT INTO omnis.evidence
               (source_uri, content_sha256, acquired_at, acquisition_method, declared_license,
                submitted_by, record_json, previous_hash, record_hash, idempotency_key)
               VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, NULL)""",
            ("https://mismatched.example/uri", clean["content_sha256"],
             datetime.fromisoformat(clean["acquired_at"].replace("Z", "+00:00")),
             clean["acquisition_method"], clean["license"],
             clean["submitted_by"], json.dumps(clean), previous_hash, digest),
        )
        # The deliberately corrupted row must be visible to verification but must
        # not poison the shared disposable database for later integration tests.
        ledger = PostgresEvidenceLedger(
            postgres_dsn,
            connect_factory=lambda: TransactionView(db),
        )
        result = ledger.verify()
        db.rollback()

    assert result["valid"] is False
    assert result["reason"] == "column_mismatch"


def test_evidence_validation_rejects_oversized_idempotency_keys():
    from omnis.evidence import EvidenceValidationError, _validate

    record = {**_record("oversized-key"), "idempotency_key": "x" * 257}
    with pytest.raises(EvidenceValidationError, match="256 UTF-8 bytes"):
        _validate(record)

def test_postgres_preserves_signed_attestation_in_hash_chain(postgres_dsn):
    import base64
    import hashlib
    import json
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    marker = "attested-" + uuid4().hex
    record = _record(marker)
    statement = {
        "version": "omnis-fetch-attestation-v1",
        "claim": "platform_observed_fetch",
        "source_uri": record["source_uri"],
        "acquired_at": record["acquired_at"],
        "content_sha256": record["content_sha256"],
        "fetcher_id": marker,
    }
    key = Ed25519PrivateKey.generate()
    public_bytes = key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    canonical = json.dumps(statement, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    record["provenance_attestation"] = {
        "statement": statement,
        "algorithm": "Ed25519",
        "key_id": hashlib.sha256(public_bytes).hexdigest(),
        "public_key_b64": base64.urlsafe_b64encode(public_bytes).decode("ascii").rstrip("="),
        "signature_b64": base64.urlsafe_b64encode(key.sign(canonical)).decode("ascii").rstrip("="),
    }

    ledger = _ledger(postgres_dsn)
    first = ledger.append(record)
    second = ledger.append(_record(marker + "-next"))
    listed = ledger.list(limit=10, before=second["sequence"] + 1)
    attested = next(item for item in listed if item["sequence"] == first["sequence"])
    assert attested["provenance_attestation"] == record["provenance_attestation"]
    assert ledger.verify()["valid"] is True



def _create_tenant_owner(dsn: str, marker: str) -> tuple[str, str]:
    import psycopg

    with psycopg.connect(dsn) as db:
        tenant = uuid4()
        db.execute("SELECT set_config('omnis.tenant_id', %s, true)", (str(tenant),))
        db.execute(
            "INSERT INTO omnis.tenant (tenant_id, slug, display_name) VALUES (%s, %s, %s)",
            (tenant, "t-" + marker.lower().replace("_", "-")[:40], "Tenant " + marker[:20]),
        )
        principal = db.execute(
            "INSERT INTO omnis.principal (email, display_name) VALUES (%s, %s) RETURNING principal_id",
            (marker + "@example.test", "Owner " + marker[:20]),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role) VALUES (%s, %s, 'owner')",
            (tenant, principal),
        )
    return str(tenant), str(principal)


def test_tenant_evidence_isolation_idempotency_and_audit(postgres_dsn):
    from omnis.postgres_tenant_audit import PostgresTenantAuditLog
    from omnis.postgres_tenant_evidence import PostgresTenantEvidenceLedger

    marker = uuid4().hex
    tenant_a, actor_a = _create_tenant_owner(postgres_dsn, "a" + marker)
    tenant_b, actor_b = _create_tenant_owner(postgres_dsn, "b" + marker)
    audit = PostgresTenantAuditLog(postgres_dsn)
    ledger = PostgresTenantEvidenceLedger(postgres_dsn)
    key = "tenant-retry-" + marker

    first = ledger.append_with_audit(
        {**_record("tenant-a-" + marker), "idempotency_key": key},
        tenant_a, actor_a, audit,
    )
    replay = ledger.append_with_audit(
        {**_record("tenant-a-" + marker), "idempotency_key": key},
        tenant_a, actor_a, audit,
    )
    other_tenant = ledger.append_with_audit(
        {**_record("tenant-b-" + marker), "idempotency_key": key},
        tenant_b, actor_b, audit,
    )

    assert replay["sequence"] == first["sequence"]
    assert replay["idempotent_replay"] is True
    assert first["submitted_by"] == actor_a
    assert other_tenant["submitted_by"] == actor_b
    assert len(ledger.list(tenant_a)) == 1
    assert len(ledger.list(tenant_b)) == 1
    assert ledger.verify(tenant_a)["valid"] is True
    assert ledger.verify(tenant_b)["valid"] is True
    assert audit.verify(tenant_a)["valid"] is True
    assert audit.verify(tenant_b)["valid"] is True


def test_tenant_evidence_table_enforces_rls_and_immutability(postgres_dsn):
    import psycopg

    with psycopg.connect(postgres_dsn) as db:
        flags = db.execute(
            """SELECT relrowsecurity, relforcerowsecurity
               FROM pg_class WHERE oid = 'omnis.tenant_evidence'::regclass"""
        ).fetchone()
        assert flags == (True, True)
        policies = db.execute(
            "SELECT count(*) FROM pg_policies WHERE schemaname = 'omnis' AND tablename = 'tenant_evidence'"
        ).fetchone()[0]
        assert policies == 1
        identity_flags = db.execute(
            """SELECT relname, relrowsecurity, relforcerowsecurity
               FROM pg_class
               WHERE oid IN ('omnis.tenant'::regclass,
                             'omnis.tenant_membership'::regclass,
                             'omnis.api_credential'::regclass)"""
        ).fetchall()
        assert len(identity_flags) == 3
        assert all(row[1] and row[2] for row in identity_flags)

    from omnis.postgres_audit import PostgresAuditLog
    from omnis.postgres_tenant_evidence import PostgresTenantEvidenceLedger

    tenant, actor = _create_tenant_owner(postgres_dsn, "immut-" + uuid4().hex)
    row = PostgresTenantEvidenceLedger(postgres_dsn).append_with_audit(
        _record("immutable-tenant-" + uuid4().hex), tenant, actor,
        PostgresAuditLog(postgres_dsn),
    )
    with pytest.raises(psycopg.Error):
        with psycopg.connect(postgres_dsn) as db:
            db.execute(
                "UPDATE omnis.tenant_evidence SET submitted_by = 'tampered' WHERE tenant_id = %s AND sequence = %s",
                (tenant, row["sequence"]),
            )


def test_tenant_admin_member_lifecycle_and_credential_revocation(postgres_dsn):
    from omnis.identity import InvalidCredential, authenticate_api_key
    from omnis.postgres_tenant_audit import PostgresTenantAuditLog
    from omnis.tenant_admin import TenantAdminError, TenantAdminStore

    marker = uuid4().hex
    tenant, owner = _create_tenant_owner(postgres_dsn, "admin-" + marker)
    pepper = "integration-test-pepper-that-is-at-least-32-characters"
    audit = PostgresTenantAuditLog(postgres_dsn)
    admin = TenantAdminStore(postgres_dsn, pepper)

    with pytest.raises(TenantAdminError, match="last active tenant owner"):
        admin.update_member(tenant, owner, "admin", "active", owner, "owner", audit)

    member = admin.add_member(
        tenant, "member-" + marker + "@example.test", "Tenant Member", "reader", owner, "owner", audit
    )
    issued = admin.issue_credential(
        tenant, member["principal_id"], "integration-test", 30, owner, "owner", audit
    )
    authenticated = authenticate_api_key(
        issued["api_token_once"], tenant, dsn=postgres_dsn, pepper=pepper
    )
    assert authenticated.principal_id == member["principal_id"]
    assert authenticated.role == "reader"

    tenant_b, owner_b = _create_tenant_owner(postgres_dsn, "other-" + marker)
    admin.add_member(
        tenant_b, "member-" + marker + "@example.test", "Tenant Member", "reader", owner_b, "owner", audit
    )
    with pytest.raises(InvalidCredential):
        authenticate_api_key(
            issued["api_token_once"], tenant_b, dsn=postgres_dsn, pepper=pepper
        )

    admin.update_member(tenant, member["principal_id"], "reader", "suspended", owner, "owner", audit)
    with pytest.raises(InvalidCredential):
        authenticate_api_key(
            issued["api_token_once"], tenant, dsn=postgres_dsn, pepper=pepper
        )
    admin.update_member(tenant, member["principal_id"], "reader", "active", owner, "owner", audit)
    with pytest.raises(InvalidCredential):
        authenticate_api_key(
            issued["api_token_once"], tenant, dsn=postgres_dsn, pepper=pepper
        )

    admin.update_member(tenant, member["principal_id"], "owner", "active", owner, "owner", audit)
    admin.update_member(tenant, member["principal_id"], "owner", "suspended", owner, "owner", audit)
    with pytest.raises(TenantAdminError, match="only an owner may reactivate"):
        admin.add_member(
            tenant, "member-" + marker + "@example.test", "Tenant Member",
            "reader", owner, "admin", audit,
        )
    admin.add_member(
        tenant, "member-" + marker + "@example.test", "Tenant Member",
        "owner", owner, "owner", audit,
    )

    admin_member = admin.add_member(
        tenant, "tenant-admin-" + marker + "@example.test", "Tenant Admin", "admin", owner, "owner", audit
    )
    owner_credential = admin.issue_credential(
        tenant, owner, "owner-credential", 30, owner, "owner", audit
    )
    with pytest.raises(TenantAdminError, match="only an owner may revoke"):
        admin.revoke_credential(
            tenant, owner_credential["credential_id"], admin_member["principal_id"], "admin", audit
        )

    admin.update_member(tenant, owner, "admin", "active", owner, "owner", audit)
    assert {item["role"] for item in admin.list_members(tenant, owner)} == {"owner", "admin"}
    overview = admin.overview(tenant, owner)
    assert overview["credential_count"] == 2
    assert overview["active_credential_count"] == 1
    assert len(admin.list_credentials(tenant, owner)) == 2
    assert audit.verify(tenant)["valid"] is True


def test_tenant_audit_chains_are_isolated_and_append_only(postgres_dsn):
    import psycopg
    from omnis.postgres_tenant_audit import PostgresTenantAuditLog

    marker = uuid4().hex
    tenant_a, actor_a = _create_tenant_owner(postgres_dsn, "audit-a-" + marker)
    tenant_b, actor_b = _create_tenant_owner(postgres_dsn, "audit-b-" + marker)
    audit = PostgresTenantAuditLog(postgres_dsn)

    first_a = audit.record("tenant.test.one", {
        "tenant_id": tenant_a, "resource": "alpha",
    }, actor=actor_a)
    second_a = audit.record("tenant.test.two", {
        "tenant_id": tenant_a, "resource": "beta",
    }, actor=actor_a)
    first_b = audit.record("tenant.test.one", {
        "tenant_id": tenant_b, "resource": "other",
    }, actor=actor_b)

    assert first_a["i"] == 0
    assert second_a["i"] == 1
    assert first_b["i"] == 0
    assert audit.verify(tenant_a)["valid"] is True
    assert audit.verify(tenant_b)["valid"] is True
    assert [event["payload"]["resource"] for event in audit.list(tenant_a)] == ["alpha", "beta"]
    assert [event["payload"]["resource"] for event in audit.list(tenant_b)] == ["other"]

    flags_connection = psycopg.connect(postgres_dsn)
    with flags_connection:
        flags = flags_connection.execute(
            """SELECT relrowsecurity, relforcerowsecurity
               FROM pg_class WHERE oid = 'omnis.tenant_audit_event'::regclass"""
        ).fetchone()
        assert flags == (True, True)
    flags_connection.close()
    with pytest.raises(psycopg.Error):
        with psycopg.connect(postgres_dsn) as db:
            db.execute(
                "UPDATE omnis.tenant_audit_event SET event_type = 'tampered' WHERE tenant_id = %s AND event_index = 0",
                (tenant_a,),
            )


def test_tenant_credentials_fail_closed_for_expiry_revocation_and_disabled_identity(postgres_dsn):
    """Authentication must reject credentials after every lifecycle invalidation."""
    import psycopg
    from omnis.identity import InvalidCredential, authenticate_api_key
    from omnis.postgres_tenant_audit import PostgresTenantAuditLog
    from omnis.tenant_admin import TenantAdminStore

    marker = uuid4().hex
    pepper = "integration-test-pepper-that-is-at-least-32-characters"
    audit = PostgresTenantAuditLog(postgres_dsn)
    admin = TenantAdminStore(postgres_dsn, pepper)
    cases = []

    for state in ("expired", "revoked", "principal_disabled", "tenant_suspended"):
        tenant, owner = _create_tenant_owner(postgres_dsn, f"lifecycle-{state}-{marker}")
        issued = admin.issue_credential(
            tenant, owner, f"lifecycle-{state}", 30, owner, "owner", audit
        )
        cases.append((state, tenant, owner, issued))

    with psycopg.connect(postgres_dsn) as db:
        for state, tenant, owner, issued in cases:
            db.execute("SELECT set_config('omnis.tenant_id', %s, true)", (tenant,))
            if state in {"expired", "revoked"}:
                if state == "expired":
                    db.execute(
                        """UPDATE omnis.api_credential
                           SET expires_at = now() - interval '1 second'
                           WHERE credential_id = %s AND tenant_id = %s""",
                        (issued["credential_id"], tenant),
                    )
                else:
                    db.execute(
                        """UPDATE omnis.api_credential SET revoked_at = now()
                           WHERE credential_id = %s AND tenant_id = %s""",
                        (issued["credential_id"], tenant),
                    )
            elif state == "principal_disabled":
                db.execute(
                    "UPDATE omnis.principal SET status = 'disabled' WHERE principal_id = %s",
                    (owner,),
                )
            elif state == "tenant_suspended":
                db.execute(
                    "UPDATE omnis.tenant SET status = 'suspended' WHERE tenant_id = %s",
                    (tenant,),
                )

    for state, tenant, _owner, issued in cases:
        with pytest.raises(InvalidCredential):
            authenticate_api_key(
                issued["api_token_once"], tenant, dsn=postgres_dsn, pepper=pepper
            )

def test_evidence_idempotency_migration_created_valid_partial_unique_index(postgres_dsn):
    """Migration 004 must leave its concurrently-created partial index usable."""
    import psycopg

    with psycopg.connect(postgres_dsn) as db:
        index = db.execute(
            """
            SELECT idx.indisunique, idx.indisvalid, idx.indisready,
                   pg_get_expr(idx.indpred, idx.indrelid) AS predicate
            FROM pg_index AS idx
            JOIN pg_class AS index_class ON index_class.oid = idx.indexrelid
            JOIN pg_namespace AS namespace ON namespace.oid = index_class.relnamespace
            WHERE namespace.nspname = 'omnis'
              AND index_class.relname = 'evidence_idempotency_key_uq'
            """
        ).fetchone()

    assert index is not None
    assert index[0:3] == (True, True, True)
    assert "idempotency_key IS NOT NULL" in index[3]
