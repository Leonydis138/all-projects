"""Tests for authenticated worker result transport and credential audience isolation."""
from __future__ import annotations

import json
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnis.postgres_audit import PostgresAuditLog
from omnis.postgres_validation_evidence import PostgresValidationEvidenceCollector
from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
from omnis.validation_worker_credentials import (
    WORKER_RESULT_CREDENTIAL_AUDIENCE,
    WorkerCredentialVerifier,
    issue_worker_credential,
)
from omnis.validation_result_transport import create_worker_result_router
from omnis.validation_worker_runtime import (
    WorkerClaimRuntimeConfigurationError,
    build_worker_result_router_from_env,
)


WORKER = "worker-result-01"
ATTEMPT = str(uuid4())


def fixture():
    credential_key = Ed25519PrivateKey.generate()
    credential_public = public_key_bytes(credential_key)
    credential_id = key_id_for_public_key(credential_public)
    verifier = WorkerCredentialVerifier(
        trusted_public_keys={credential_id: credential_public},
        trusted_worker_ids={credential_id: WORKER},
        audience=WORKER_RESULT_CREDENTIAL_AUDIENCE,
    )
    collector = PostgresValidationEvidenceCollector(
        "postgresql://collector.invalid/db",
        trusted_scheduler_keys={"scheduler": b"s" * 32},
        trusted_worker_keys={"worker": b"w" * 32},
        trusted_worker_ids={"worker": WORKER},
        allowed_profiles={"python-ci": {
            "profile_version": "1.0.0",
            "image_digest": "sha256:" + "a" * 64,
            "command_sha256": "b" * 64,
        }},
        expected_audience={"worker": WORKER},
        collector_principal_id=str(uuid4()),
    )
    audit = PostgresAuditLog("postgresql://collector.invalid/db")
    app = FastAPI()
    app.include_router(create_worker_result_router(
        collector=collector, audit_log=audit, verifier=verifier
    ))
    # require_https is on by default; the test client must present an https origin.
    return TestClient(app, base_url="https://testserver"), credential_key, verifier, collector


def body():
    return {
        "schema": "omnis-validation-result-submission-v1",
        "tenant_id": str(uuid4()),
        "job_id": str(uuid4()),
        "manifest_document": {"payload": {"tenant_id": "signed"}},
        "result_document": {"payload": {"worker_id": WORKER, "attempt_id": ATTEMPT}},
    }


def test_result_endpoint_authenticates_and_delegates_full_envelope():
    client, key, _, collector = fixture()
    calls = []
    collector.record_verified_result = lambda **kwargs: calls.append(kwargs) or {
        "validation_id": str(uuid4()), "status": "passed", "idempotent_replay": False
    }
    token = issue_worker_credential(
        worker_id=WORKER, attempt_id=ATTEMPT, private_key=key, audience=WORKER_RESULT_CREDENTIAL_AUDIENCE
    )
    response = client.post(
        "/internal/validation/results",
        json=body(),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert len(calls) == 1
    assert calls[0]["manifest_document"] == body()["manifest_document"]
    assert calls[0]["result_document"] == body()["result_document"]


def test_result_endpoint_rejects_claim_audience_credential_before_collector():
    client, key, _, collector = fixture()
    calls = []
    collector.record_verified_result = lambda **kwargs: calls.append(kwargs)
    token = issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key)
    response = client.post(
        "/internal/validation/results", json=body(),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401
    assert calls == []


def test_result_endpoint_rejects_worker_identity_spoofing_before_collector():
    client, key, _, collector = fixture()
    calls = []
    collector.record_verified_result = lambda **kwargs: calls.append(kwargs)
    payload = body()
    payload["result_document"]["payload"]["worker_id"] = "worker-other"
    token = issue_worker_credential(
        worker_id=WORKER, attempt_id=ATTEMPT, private_key=key, audience=WORKER_RESULT_CREDENTIAL_AUDIENCE
    )
    response = client.post(
        "/internal/validation/results", json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 403
    assert calls == []


def test_result_endpoint_rejects_credential_from_another_attempt():
    client, key, _, collector = fixture()
    calls = []
    collector.record_verified_result = lambda **kwargs: calls.append(kwargs)
    payload = body()
    payload["result_document"]["payload"]["attempt_id"] = str(uuid4())
    token = issue_worker_credential(
        worker_id=WORKER, attempt_id=ATTEMPT, private_key=key,
        audience=WORKER_RESULT_CREDENTIAL_AUDIENCE,
    )
    response = client.post(
        "/internal/validation/results", json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401
    assert calls == []


def test_result_endpoint_rejects_duplicate_json_keys():
    client, key, _, collector = fixture()
    calls = []
    collector.record_verified_result = lambda **kwargs: calls.append(kwargs)
    token = issue_worker_credential(
        worker_id=WORKER, attempt_id=ATTEMPT, private_key=key, audience=WORKER_RESULT_CREDENTIAL_AUDIENCE
    )
    response = client.post(
        "/internal/validation/results",
        content=b'{"schema":"x","schema":"y"}',
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert calls == []


def test_result_runtime_is_disabled_by_default_and_fails_closed_when_partial():
    assert build_worker_result_router_from_env({}) is None
    with pytest.raises(WorkerClaimRuntimeConfigurationError, match="missing"):
        build_worker_result_router_from_env({
            "OMNIS_VALIDATION_RESULT_SUBMIT_ENABLED": "true"
        })


def test_result_runtime_builds_router_from_distinct_provisioned_keyrings():
    import base64

    def provisioned_key():
        key = Ed25519PrivateKey.generate()
        public = public_key_bytes(key)
        key_id = key_id_for_public_key(public)
        encoded = base64.urlsafe_b64encode(public).decode("ascii").rstrip("=")
        return key_id, encoded

    credential_id, credential_public = provisioned_key()
    worker_id, worker_public = provisioned_key()
    scheduler_id, scheduler_public = provisioned_key()
    env = {
        "OMNIS_VALIDATION_RESULT_SUBMIT_ENABLED": "true",
        "OMNIS_VALIDATION_RESULT_SUBMIT_HTTPS_TERMINATION_CONFIRMED": "true",
        "OMNIS_VALIDATION_RESULT_DATABASE_URL": "postgresql://omnis_validation_collector_login:unused@db.invalid/omnis",
        "OMNIS_VALIDATION_RESULT_COLLECTOR_PRINCIPAL_ID": str(uuid4()),
        "OMNIS_VALIDATION_RESULT_CREDENTIAL_PUBLIC_KEYS_JSON": json.dumps({credential_id: credential_public}),
        "OMNIS_VALIDATION_RESULT_CREDENTIAL_WORKER_IDS_JSON": json.dumps({credential_id: WORKER}),
        "OMNIS_VALIDATION_RESULT_WORKER_PUBLIC_KEYS_JSON": json.dumps({worker_id: worker_public}),
        "OMNIS_VALIDATION_RESULT_SCHEDULER_PUBLIC_KEYS_JSON": json.dumps({scheduler_id: scheduler_public}),
        "OMNIS_VALIDATION_RESULT_WORKER_IDS_JSON": json.dumps({worker_id: WORKER}),
        "OMNIS_VALIDATION_RESULT_ALLOWED_PROFILES_JSON": json.dumps({
            "python-ci": {
                "profile_version": "1.0.0",
                "image_digest": "sha256:" + "a" * 64,
                "command_sha256": "b" * 64,
            }
        }),
    }
    router = build_worker_result_router_from_env(env)
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    response = TestClient(app).post("/v1/internal/validation/results", json={})
    assert response.status_code == 400
    assert response.json()["detail"] == "https_required"


def test_result_runtime_requires_dedicated_collector_login():
    import base64

    def provisioned_key():
        key = Ed25519PrivateKey.generate()
        public = public_key_bytes(key)
        key_id = key_id_for_public_key(public)
        encoded = base64.urlsafe_b64encode(public).decode("ascii").rstrip("=")
        return key_id, encoded

    credential_id, credential_public = provisioned_key()
    worker_id, worker_public = provisioned_key()
    scheduler_id, scheduler_public = provisioned_key()
    env = {
        "OMNIS_VALIDATION_RESULT_SUBMIT_ENABLED": "true",
        "OMNIS_VALIDATION_RESULT_SUBMIT_HTTPS_TERMINATION_CONFIRMED": "true",
        "OMNIS_VALIDATION_RESULT_DATABASE_URL": "postgresql://neondb_owner:secret@db.invalid/omnis",
        "OMNIS_VALIDATION_RESULT_COLLECTOR_PRINCIPAL_ID": str(uuid4()),
        "OMNIS_VALIDATION_RESULT_CREDENTIAL_PUBLIC_KEYS_JSON": json.dumps({credential_id: credential_public}),
        "OMNIS_VALIDATION_RESULT_CREDENTIAL_WORKER_IDS_JSON": json.dumps({credential_id: WORKER}),
        "OMNIS_VALIDATION_RESULT_WORKER_PUBLIC_KEYS_JSON": json.dumps({worker_id: worker_public}),
        "OMNIS_VALIDATION_RESULT_SCHEDULER_PUBLIC_KEYS_JSON": json.dumps({scheduler_id: scheduler_public}),
        "OMNIS_VALIDATION_RESULT_WORKER_IDS_JSON": json.dumps({worker_id: WORKER}),
        "OMNIS_VALIDATION_RESULT_ALLOWED_PROFILES_JSON": json.dumps({
            "python-ci": {
                "profile_version": "1.0.0",
                "image_digest": "sha256:" + "a" * 64,
                "command_sha256": "b" * 64,
            }
        }),
    }
    with pytest.raises(WorkerClaimRuntimeConfigurationError, match="omnis_validation_collector_login"):
        build_worker_result_router_from_env(env)
