"""Contract tests for verified worker-result persistence."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import pytest
from omnis.postgres_validation_evidence import PostgresValidationEvidenceCollector, ValidationEvidenceError
from omnis.validation_protocol import MANIFEST_SCHEMA, RESULT_SCHEMA, sign_document, canonical_json, sha256_hex

class Cursor:
    def __init__(self):
        self.statements = []
        self.returned = {"validation_id": uuid4()}
        self.dispatch = None
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def execute(self, sql, params=None): self.statements.append((sql, params))
    def fetchone(self):
        sql = self.statements[-1][0]
        if "SELECT state, worker_id, manifest_sha256, job_id" in sql: return self.dispatch
        if "SELECT validation_id, job_id, proposal_sha256" in sql: return None
        if "RETURNING validation_id" in sql: return self.returned
        if "UPDATE omnis.tenant_validation_dispatch" in sql and "RETURNING dispatch_id" in sql:
            return {"dispatch_id": uuid4()}
        return None

class DB:
    def __init__(self, cursor): self.cursor_value = cursor
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def cursor(self): return self.cursor_value

class Audit:
    def __init__(self): self.events = []
    def record_in_transaction(self, db, kind, payload, actor=None):
        self.events.append((kind, payload, actor))

def fixture():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
    scheduler = Ed25519PrivateKey.generate()
    worker = Ed25519PrivateKey.generate()
    scheduler_pub, worker_pub = public_key_bytes(scheduler), public_key_bytes(worker)
    scheduler_id, worker_id = key_id_for_public_key(scheduler_pub), key_id_for_public_key(worker_pub)
    tenant, job, actor, attempt = (str(uuid4()) for _ in range(4))
    now = datetime.now(timezone.utc)
    issued, expires = now - timedelta(seconds=10), now + timedelta(minutes=5)
    profile = {"profile_id": "python-ci", "profile_version": "1.0.0",
               "image_digest": "sha256:" + "a" * 64, "command_sha256": "b" * 64}
    manifest_payload = {"schema": MANIFEST_SCHEMA, "attempt_id": attempt, "tenant_id": tenant,
        "job_id": job, "proposal_sha256": "c" * 64, "patch_sha256": "d" * 64,
        "repository": "owner/repo", "base_commit_sha": "e" * 40, "source_tree_sha256": "f" * 64,
        **profile, "issued_at": issued.isoformat(), "expires_at": expires.isoformat(),
        "audience": "worker-east-01", "nonce": "N" * 32}
    manifest = sign_document(manifest_payload, scheduler, purpose="omnis-validation-manifest")
    result_payload = {"schema": RESULT_SCHEMA, "attempt_id": attempt,
        "manifest_sha256": sha256_hex(canonical_json(manifest)), "worker_id": "worker-east-01",
        "profile_id": profile["profile_id"], "image_digest": profile["image_digest"],
        "command_sha256": profile["command_sha256"], "started_at": (issued + timedelta(seconds=1)).isoformat(),
        "completed_at": (issued + timedelta(seconds=4)).isoformat(), "status": "passed",
        "exit_code": 0, "stdout_sha256": "1" * 64, "stderr_sha256": "2" * 64,
        "cleanup_verified": True}
    result = sign_document(result_payload, worker, purpose="omnis-validation-result")
    collector = PostgresValidationEvidenceCollector("postgresql://collector.invalid/db",
        trusted_scheduler_keys={scheduler_id: scheduler_pub}, trusted_worker_keys={worker_id: worker_pub},
        trusted_worker_ids={worker_id: "worker-east-01"}, allowed_profiles={"python-ci": profile},
        expected_audience={worker_id: "worker-east-01"}, collector_principal_id=actor)
    return collector, manifest, result, tenant, job, actor

def test_verified_result_is_inserted_and_audited():
    collector, manifest, result, tenant, job, actor = fixture()
    cursor, audit = Cursor(), Audit()
    cursor.dispatch = {"state": "running", "worker_id": "worker-east-01",
        "manifest_sha256": sha256_hex(canonical_json(manifest)), "job_id": job}
    collector._connect_factory = lambda: DB(cursor)
    saved = collector.record_verified_result(manifest_document=manifest, result_document=result,
        tenant_id=tenant, job_id=job, audit_log=audit)
    assert saved["status"] == "passed" and saved["idempotent_replay"] is False
    insert = next(item for item in cursor.statements if "INSERT INTO omnis.tenant_engineering_validation" in item[0])
    assert "public.digest" in insert[0]
    assert insert[1][2] == manifest["payload"]["proposal_sha256"]
    assert insert[1][3] == manifest["payload"]["patch_sha256"]
    assert len(audit.events) == 1
    assert audit.events[0][0] == "tenant.engineering.validation.verified"
    completion = next(item for item in cursor.statements if "UPDATE omnis.tenant_validation_dispatch" in item[0])
    assert completion[1][0] == "passed"

def test_manifest_tenant_job_mismatch_is_rejected_before_database_access():
    collector, manifest, result, tenant, job, actor = fixture()
    opened = []
    collector._connect_factory = lambda: opened.append(True)
    with pytest.raises(ValidationEvidenceError, match="tenant/job binding"):
        collector.record_verified_result(manifest_document=manifest, result_document=result,
            tenant_id=tenant, job_id=str(uuid4()), audit_log=Audit())
    assert opened == []

def test_invalid_worker_signature_is_rejected_before_database_access():
    collector, manifest, result, tenant, job, actor = fixture()
    result["signature_b64"] = "A" * 86
    opened = []
    collector._connect_factory = lambda: opened.append(True)
    with pytest.raises(ValidationEvidenceError, match="verification failed"):
        collector.record_verified_result(manifest_document=manifest, result_document=result,
            tenant_id=tenant, job_id=job, audit_log=Audit())
    assert opened == []



@pytest.mark.parametrize("dispatch_state", ["prepared", "publishing", "published", "abandoned", "failed"])
def test_result_requires_matching_running_dispatch(dispatch_state):
    collector, manifest, result, tenant, job, actor = fixture()
    cursor = Cursor()
    cursor.dispatch = {"state": dispatch_state, "worker_id": "worker-east-01",
        "manifest_sha256": sha256_hex(canonical_json(manifest)), "job_id": job}
    collector._connect_factory = lambda: DB(cursor)
    with pytest.raises(ValidationEvidenceError, match="not collectable"):
        collector.record_verified_result(manifest_document=manifest, result_document=result,
            tenant_id=tenant, job_id=job, audit_log=Audit())
    assert not any("INSERT INTO omnis.tenant_engineering_validation" in sql for sql, _ in cursor.statements)


def test_result_rejects_dispatch_manifest_or_worker_mismatch():
    collector, manifest, result, tenant, job, actor = fixture()
    cursor = Cursor()
    cursor.dispatch = {"state": "running", "worker_id": "different-worker",
        "manifest_sha256": sha256_hex(canonical_json(manifest)), "job_id": job}
    collector._connect_factory = lambda: DB(cursor)
    with pytest.raises(ValidationEvidenceError, match="dispatch identity"):
        collector.record_verified_result(manifest_document=manifest, result_document=result,
            tenant_id=tenant, job_id=job, audit_log=Audit())
