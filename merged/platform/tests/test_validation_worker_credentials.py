"""Tests for short-lived worker credentials and the authenticated claim route."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnis.validation_dispatch_claim import ValidationDispatchClaimService
from omnis.validation_protocol import canonical_json, key_id_for_public_key, public_key_bytes, sha256_hex, sign_document
from omnis.validation_worker_credentials import (
    WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    WORKER_CREDENTIAL_AUDIENCE,
    WORKER_CREDENTIAL_PURPOSE,
    WORKER_RESULT_CREDENTIAL_AUDIENCE,
    WorkerCredentialError,
    WorkerCredentialVerifier,
    create_worker_claim_router,
    issue_worker_credential,
)
from omnis.validation_dispatch_publisher import MESSAGE_SCHEMA


WORKER = "worker-vm-17"
ATTEMPT = str(uuid4())


class FakeAttemptClaimLedger:
    def __init__(self):
        self.manifest = {
            "key_id": "scheduler-test-key",
            "signature": "test-signature",
            "payload": {
                "tenant_id": str(uuid4()),
                "job_id": str(uuid4()),
                "attempt_id": ATTEMPT,
                "audience": WORKER,
            },
        }
        self.calls = []

    def claim_for_worker_by_attempt(self, *, attempt_id, worker_id):
        self.calls.append((attempt_id, worker_id))
        return {
            "tenant_id": self.manifest["payload"]["tenant_id"],
            "job_id": self.manifest["payload"]["job_id"],
            "attempt_id": attempt_id,
            "worker_id": worker_id,
            "manifest_sha256": sha256_hex(canonical_json(self.manifest)),
            "signed_manifest": self.manifest,
            "state": "running",
        }


class FakeReplayGuard:
    def __init__(self):
        self.consumed = set()

    def consume(self, *, token_id, expires_at):
        if token_id in self.consumed:
            return False
        self.consumed.add(token_id)
        return True


class FakeLedger:
    def __init__(self):
        self.calls = []
        self.result = {
            "state": "running",
            "signed_manifest": {"payload": {"attempt_id": "bound"}, "signature": "signed"},
        }

    def claim_for_worker(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


def fixture():
    key = Ed25519PrivateKey.generate()
    public = public_key_bytes(key)
    key_id = key_id_for_public_key(public)
    verifier = WorkerCredentialVerifier(
        trusted_public_keys={key_id: public},
        trusted_worker_ids={key_id: WORKER},
        replay_guard=FakeReplayGuard(),
    )
    return key, public, key_id, verifier


def envelope(worker_id=WORKER, attempt_id=ATTEMPT):
    return {
        "schema": MESSAGE_SCHEMA,
        "tenant_id": str(uuid4()),
        "job_id": str(uuid4()),
        "attempt_id": attempt_id,
        "worker_id": worker_id,
        "manifest_sha256": "a" * 64,
    }


def test_issued_credential_verifies_to_provisioned_worker():
    key, _, _, verifier = fixture()
    now = datetime.now(timezone.utc)
    token = issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key, now=now)
    assert verifier.verify(token, expected_attempt_id=ATTEMPT, now=now + timedelta(seconds=1)) == WORKER


@pytest.mark.parametrize(
    "other_audience",
    [WORKER_CREDENTIAL_AUDIENCE, WORKER_RESULT_CREDENTIAL_AUDIENCE],
)
def test_artifact_transfer_verifier_rejects_claim_and_result_credentials(other_audience):
    key, public, key_id, _ = fixture()
    verifier = WorkerCredentialVerifier(
        trusted_public_keys={key_id: public},
        trusted_worker_ids={key_id: WORKER},
        audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    )
    token = issue_worker_credential(
        worker_id=WORKER,
        attempt_id=ATTEMPT,
        private_key=key,
        audience=other_audience,
    )

    with pytest.raises(WorkerCredentialError, match="audience"):
        verifier.verify(token, expected_attempt_id=ATTEMPT)


def test_artifact_transfer_credential_is_not_accepted_by_claim_verifier():
    key, _, _, claim_verifier = fixture()
    now = datetime.now(timezone.utc)
    token = issue_worker_credential(
        worker_id=WORKER,
        attempt_id=ATTEMPT,
        private_key=key,
        audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
        now=now,
    )

    artifact_verifier = WorkerCredentialVerifier(
        trusted_public_keys=claim_verifier.trusted_public_keys,
        trusted_worker_ids=claim_verifier.trusted_worker_ids,
        audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    )
    assert artifact_verifier.verify(
        token, expected_attempt_id=ATTEMPT, now=now + timedelta(seconds=1)
    ) == WORKER
    with pytest.raises(WorkerCredentialError, match="audience"):
        claim_verifier.verify(token, expected_attempt_id=ATTEMPT, now=now + timedelta(seconds=1))


def test_expired_and_not_yet_valid_credentials_are_rejected():
    key, _, _, verifier = fixture()
    now = datetime.now(timezone.utc)
    expired = issue_worker_credential(
        worker_id=WORKER, attempt_id=ATTEMPT, private_key=key, now=now - timedelta(minutes=10)
    )
    future = issue_worker_credential(
        worker_id=WORKER, attempt_id=ATTEMPT, private_key=key, now=now + timedelta(minutes=2)
    )
    with pytest.raises(WorkerCredentialError, match="expired"):
        verifier.verify(expired, expected_attempt_id=ATTEMPT, now=now)
    with pytest.raises(WorkerCredentialError, match="not yet valid"):
        verifier.verify(future, expected_attempt_id=ATTEMPT, now=now)


def test_credential_signed_by_key_provisioned_for_another_worker_is_rejected():
    key, _, _, verifier = fixture()
    token = issue_worker_credential(worker_id="worker-vm-18", attempt_id=ATTEMPT, private_key=key)
    with pytest.raises(WorkerCredentialError, match="not provisioned"):
        verifier.verify(token, expected_attempt_id=ATTEMPT)


def test_credential_lifetime_is_bounded_at_issuance_and_verification():
    key, _, key_id, verifier = fixture()
    with pytest.raises(WorkerCredentialError, match="between 1 and 300"):
        issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key, lifetime_seconds=301)

    now = datetime.now(timezone.utc)
    payload = {
        "schema": "omnis-validation-worker-credential-v1",
        "worker_id": WORKER,
        "attempt_id": ATTEMPT,
        "audience": WORKER_CREDENTIAL_AUDIENCE,
        "token_id": str(uuid4()),
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=6)).isoformat(),
    }
    # The trusted signing key cannot make an overlong credential acceptable.
    document = sign_document(payload, key, purpose=WORKER_CREDENTIAL_PURPOSE)
    import base64
    from omnis.validation_protocol import canonical_json
    token = base64.urlsafe_b64encode(canonical_json(document)).decode().rstrip("=")
    with pytest.raises(WorkerCredentialError, match="lifetime"):
        verifier.verify(token, expected_attempt_id=ATTEMPT, now=now)


def test_key_rotation_accepts_overlap_then_revokes_retired_signing_key():
    old_key, old_public, old_id, _ = fixture()
    new_key = Ed25519PrivateKey.generate()
    new_public = public_key_bytes(new_key)
    new_id = key_id_for_public_key(new_public)
    old_token = issue_worker_credential(
        worker_id=WORKER, attempt_id=ATTEMPT, private_key=old_key
    )
    new_token = issue_worker_credential(
        worker_id=WORKER, attempt_id=ATTEMPT, private_key=new_key
    )

    overlap = WorkerCredentialVerifier(
        trusted_public_keys={old_id: old_public, new_id: new_public},
        trusted_worker_ids={old_id: WORKER, new_id: WORKER},
    )
    assert overlap.verify(old_token, expected_attempt_id=ATTEMPT) == WORKER
    assert overlap.verify(new_token, expected_attempt_id=ATTEMPT) == WORKER

    retired = WorkerCredentialVerifier(
        trusted_public_keys={new_id: new_public},
        trusted_worker_ids={new_id: WORKER},
    )
    assert retired.verify(new_token, expected_attempt_id=ATTEMPT) == WORKER
    with pytest.raises(WorkerCredentialError):
        retired.verify(old_token, expected_attempt_id=ATTEMPT)


def test_claim_verification_consumes_a_credential_exactly_once():
    key, _, _, verifier = fixture()
    token = issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key)
    assert verifier.verify(token, expected_attempt_id=ATTEMPT, consume=True) == WORKER
    with pytest.raises(WorkerCredentialError, match="already been consumed"):
        verifier.verify(token, expected_attempt_id=ATTEMPT, consume=True)


def test_claim_router_requires_durable_replay_guard():
    key, _, key_id, _ = fixture()
    verifier = WorkerCredentialVerifier(
        trusted_public_keys={key_id: public_key_bytes(key)},
        trusted_worker_ids={key_id: WORKER},
    )
    service = ValidationDispatchClaimService(
        ledger=FakeLedger(), control_plane_principal_id=str(uuid4())
    )
    with pytest.raises(ValueError, match="durable worker credential replay guard"):
        create_worker_claim_router(service=service, verifier=verifier)


def test_credential_cannot_be_replayed_for_a_different_attempt():
    key, _, _, verifier = fixture()
    token = issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key)
    with pytest.raises(WorkerCredentialError, match="not bound to this attempt"):
        verifier.verify(token, expected_attempt_id=str(uuid4()))


def test_circleci_attempt_only_claim_uses_authenticated_attempt_and_worker():
    key, _, _, verifier = fixture()
    ledger = FakeAttemptClaimLedger()
    service = ValidationDispatchClaimService(ledger=ledger)
    app = FastAPI()
    app.include_router(create_worker_claim_router(
        service=service, verifier=verifier,
        route_path="/internal/validation/circleci/dispatch/claim",
    ))
    client = TestClient(app)
    token = issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key)
    response = client.post(
        "/internal/validation/circleci/dispatch/claim",
        json={"attempt_id": ATTEMPT},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["attempt_id"] == ATTEMPT
    assert payload["worker_id"] == WORKER
    assert payload["signed_manifest"]["payload"]["attempt_id"] == ATTEMPT
    assert ledger.calls == [(ATTEMPT, WORKER)]


def test_claim_route_rejects_replayed_bearer_before_second_ledger_access():
    key, _, _, verifier = fixture()
    ledger = FakeLedger()
    service = ValidationDispatchClaimService(
        ledger=ledger, control_plane_principal_id=str(uuid4())
    )
    app = FastAPI()
    app.include_router(create_worker_claim_router(service=service, verifier=verifier))
    client = TestClient(app)
    body = envelope()
    token = issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key)
    headers = {"Authorization": f"Bearer {token}"}

    first = client.post("/internal/validation/dispatch/claim", json=body, headers=headers)
    replay = client.post("/internal/validation/dispatch/claim", json=body, headers=headers)

    assert first.status_code == 200
    assert replay.status_code == 401
    assert replay.json()["detail"] == "worker_credential_invalid"
    assert len(ledger.calls) == 1


def test_claim_route_rejects_attempt_mismatch_before_ledger_access():
    key, _, _, verifier = fixture()
    ledger = FakeLedger()
    service = ValidationDispatchClaimService(
        ledger=ledger, control_plane_principal_id=str(uuid4())
    )
    app = FastAPI()
    app.include_router(create_worker_claim_router(service=service, verifier=verifier))
    response = TestClient(app).post(
        "/internal/validation/dispatch/claim",
        json=envelope(attempt_id=str(uuid4())),
        headers={"Authorization": f"Bearer {issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key)}"},
    )
    assert response.status_code == 401
    assert ledger.calls == []


def test_tampered_credential_is_rejected():
    key, _, _, verifier = fixture()
    token = issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key)
    altered = ("A" if token[0] != "A" else "B") + token[1:]
    with pytest.raises(WorkerCredentialError):
        verifier.verify(altered, expected_attempt_id=ATTEMPT)


def test_claim_route_authenticates_before_calling_ledger():
    key, _, _, verifier = fixture()
    ledger = FakeLedger()
    service = ValidationDispatchClaimService(
        ledger=ledger, control_plane_principal_id=str(uuid4())
    )
    app = FastAPI()
    app.include_router(create_worker_claim_router(service=service, verifier=verifier))
    client = TestClient(app)
    body = envelope()
    token = issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key)

    response = client.post(
        "/internal/validation/dispatch/claim",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["signed_manifest"] == ledger.result["signed_manifest"]
    assert ledger.calls[0]["worker_id"] == WORKER


def test_claim_route_rejects_duplicate_json_fields_without_database_access():
    key, _, _, verifier = fixture()
    ledger = FakeLedger()
    service = ValidationDispatchClaimService(
        ledger=ledger, control_plane_principal_id=str(uuid4())
    )
    app = FastAPI()
    app.include_router(create_worker_claim_router(service=service, verifier=verifier))
    client = TestClient(app)
    token = issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key)
    envelope_json = (
        '{"schema":"' + MESSAGE_SCHEMA + '",'
        '"tenant_id":"' + str(uuid4()) + '",'
        '"job_id":"' + str(uuid4()) + '",'
        '"attempt_id":"' + str(uuid4()) + '",'
        '"worker_id":"' + WORKER + '",'
        '"worker_id":"worker-vm-18",'
        '"manifest_sha256":"' + ('a' * 64) + '"}'
    )

    response = client.post(
        "/internal/validation/dispatch/claim",
        content=envelope_json,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "dispatch_envelope_invalid"
    assert ledger.calls == []


def test_claim_route_rejects_missing_or_invalid_credentials_without_database_access():
    key, _, _, verifier = fixture()
    ledger = FakeLedger()
    service = ValidationDispatchClaimService(
        ledger=ledger, control_plane_principal_id=str(uuid4())
    )
    app = FastAPI()
    app.include_router(create_worker_claim_router(service=service, verifier=verifier))
    client = TestClient(app)

    missing = client.post("/internal/validation/dispatch/claim", json=envelope())
    invalid = client.post(
        "/internal/validation/dispatch/claim",
        json=envelope(),
        headers={"Authorization": "Bearer not-a-valid-token"},
    )

    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert ledger.calls == []


def test_claim_route_rejects_queue_worker_spoofing_before_database_access():
    key, _, _, verifier = fixture()
    ledger = FakeLedger()
    service = ValidationDispatchClaimService(
        ledger=ledger, control_plane_principal_id=str(uuid4())
    )
    app = FastAPI()
    app.include_router(create_worker_claim_router(service=service, verifier=verifier))
    client = TestClient(app)
    token = issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key)

    response = client.post(
        "/internal/validation/dispatch/claim",
        json=envelope(worker_id="worker-vm-18"),
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 403
    assert ledger.calls == []


def test_claim_route_rejects_oversized_body_before_json_parsing():
    key, _, _, verifier = fixture()
    ledger = FakeLedger()
    service = ValidationDispatchClaimService(
        ledger=ledger, control_plane_principal_id=str(uuid4())
    )
    app = FastAPI()
    app.include_router(create_worker_claim_router(service=service, verifier=verifier))
    client = TestClient(app)
    token = issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key)

    response = client.post(
        "/internal/validation/dispatch/claim",
        content=b'{"payload":"' + (b"x" * 5000) + b'"}',
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )

    assert response.status_code == 413
    assert ledger.calls == []


def test_claim_route_requires_json_content_type():
    key, _, _, verifier = fixture()
    ledger = FakeLedger()
    service = ValidationDispatchClaimService(
        ledger=ledger, control_plane_principal_id=str(uuid4())
    )
    app = FastAPI()
    app.include_router(create_worker_claim_router(service=service, verifier=verifier))
    client = TestClient(app)
    token = issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key)

    response = client.post(
        "/internal/validation/dispatch/claim",
        content=b"{}",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "text/plain",
        },
    )

    assert response.status_code == 415
    assert ledger.calls == []


def test_noncanonical_base64url_alias_of_signed_credential_is_rejected():
    import base64

    key, _, _, verifier = fixture()
    token = issue_worker_credential(worker_id=WORKER, attempt_id=ATTEMPT, private_key=key)
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    remainder = len(token) % 4
    assert remainder in {2, 3}
    last = alphabet.index(token[-1])
    if remainder == 2:
        alias = (last & 0b110000) | ((last + 1) & 0b001111)
    else:
        alias = (last & 0b111100) | ((last + 1) & 0b000011)
    altered = token[:-1] + alphabet[alias]
    original_bytes = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    altered_bytes = base64.urlsafe_b64decode(altered + "=" * (-len(altered) % 4))
    assert altered_bytes == original_bytes
    with pytest.raises(WorkerCredentialError, match="encoding"):
        verifier.verify(altered, expected_attempt_id=ATTEMPT)
