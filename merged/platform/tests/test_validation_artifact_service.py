from __future__ import annotations

import hashlib
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
from omnis.validation_worker_credentials import (
    WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    WorkerCredentialVerifier,
    issue_worker_credential,
)
from omnis.validation_artifact_service import (
    ImmutableAttemptArtifactStore,
    create_artifact_transfer_router,
)

WORKER = "worker-vm-17"


class Authorizer:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.calls = []
        self.receipt_calls = []
        self.receipt_allowed = True

    def authorize(self, *, worker_id, attempt_id):
        self.calls.append((worker_id, attempt_id))
        return self.allowed

    def verify_receipt(self, *, worker_id, attempt_id, artifact_name, sha256, size_bytes):
        self.receipt_calls.append((worker_id, attempt_id, artifact_name, sha256, size_bytes))
        return self.receipt_allowed


@pytest.fixture
def service(tmp_path):
    key = Ed25519PrivateKey.generate()
    public = public_key_bytes(key)
    key_id = key_id_for_public_key(public)
    verifier = WorkerCredentialVerifier(
        trusted_public_keys={key_id: public},
        trusted_worker_ids={key_id: WORKER},
        audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    )
    authorizer = Authorizer()
    store = ImmutableAttemptArtifactStore(tmp_path / "private-artifacts", max_bytes=1024)
    app = FastAPI()
    app.include_router(create_artifact_transfer_router(
        verifier=verifier, authorizer=authorizer, store=store, require_https=False
    ), prefix="/v1")
    token = lambda attempt: issue_worker_credential(
        worker_id=WORKER, attempt_id=attempt, private_key=key,
        audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    )
    return TestClient(app), authorizer, token, store


def test_upload_download_round_trip_and_exact_receipt(service):
    client, authorizer, token, _ = service
    attempt = str(uuid4())
    body = b"snapshot archive"
    digest = hashlib.sha256(body).hexdigest()
    response = client.put(
        f"/v1/attempts/{attempt}/artifacts/snapshot.tar",
        content=body,
        headers={
            "Authorization": f"Bearer {token(attempt)}",
            "Content-Type": "application/octet-stream",
            "X-OMNIS-Artifact-SHA256": digest,
        },
    )
    assert response.status_code == 201
    assert response.json() == {
        "attempt_id": attempt, "artifact_name": "snapshot.tar",
        "sha256": digest, "size_bytes": len(body),
    }
    downloaded = client.get(
        f"/v1/attempts/{attempt}/artifacts/snapshot.tar",
        headers={"Authorization": f"Bearer {token(attempt)}"},
    )
    assert downloaded.status_code == 200
    assert downloaded.content == body
    assert downloaded.headers["x-omnis-artifact-sha256"] == digest
    assert downloaded.headers["x-omnis-attempt-id"] == attempt
    assert downloaded.headers["cache-control"] == "no-store"
    assert authorizer.calls == [(WORKER, attempt), (WORKER, attempt)]
    assert authorizer.receipt_calls == [(WORKER, attempt, "snapshot.tar", digest, len(body))]


def test_existing_object_is_immutable_and_cannot_be_overwritten(service):
    client, _, token, _ = service
    attempt = str(uuid4())
    headers = {
        "Authorization": f"Bearer {token(attempt)}",
        "Content-Type": "application/octet-stream",
        "X-OMNIS-Artifact-SHA256": hashlib.sha256(b"first").hexdigest(),
    }
    url = f"/v1/attempts/{attempt}/artifacts/patch.diff"
    assert client.put(url, content=b"first", headers=headers).status_code == 201
    headers["X-OMNIS-Artifact-SHA256"] = hashlib.sha256(b"second").hexdigest()
    assert client.put(url, content=b"second", headers=headers).status_code == 409
    assert client.get(url, headers={"Authorization": f"Bearer {token(attempt)}"}).content == b"first"


def test_authorization_denial_and_credential_scope_are_enforced(service):
    client, authorizer, token, _ = service
    attempt = str(uuid4())
    authorizer.allowed = False
    response = client.get(
        f"/v1/attempts/{attempt}/artifacts/snapshot.tar",
        headers={"Authorization": f"Bearer {token(attempt)}"},
    )
    assert response.status_code == 403
    authorizer.allowed = True
    other = str(uuid4())
    response = client.get(
        f"/v1/attempts/{other}/artifacts/snapshot.tar",
        headers={"Authorization": f"Bearer {token(attempt)}"},
    )
    assert response.status_code == 401


@pytest.mark.parametrize("artifact", ["../secret", "metadata.json", ""])
def test_unknown_artifact_names_are_not_exposed(service, artifact):
    client, _, token, _ = service
    attempt = str(uuid4())
    response = client.get(
        f"/v1/attempts/{attempt}/artifacts/{artifact}",
        headers={"Authorization": f"Bearer {token(attempt)}"},
    )
    assert response.status_code in {404, 405}


def test_upload_rejects_digest_mismatch_and_oversize(service):
    client, _, token, _ = service
    attempt = str(uuid4())
    url = f"/v1/attempts/{attempt}/artifacts/snapshot.tar"
    headers = {
        "Authorization": f"Bearer {token(attempt)}",
        "Content-Type": "application/octet-stream",
        "X-OMNIS-Artifact-SHA256": "0" * 64,
    }
    assert client.put(url, content=b"wrong", headers=headers).status_code == 422
    headers["X-OMNIS-Artifact-SHA256"] = hashlib.sha256(b"x" * 1025).hexdigest()
    assert client.put(url, content=b"x" * 1025, headers=headers).status_code == 413


def test_store_refuses_symlink_attempt_directory(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    attempt = str(uuid4())
    (root / attempt).symlink_to(outside, target_is_directory=True)
    store = ImmutableAttemptArtifactStore(root)
    with pytest.raises(OSError):
        store.put(
            attempt_id=attempt, artifact_name="patch.diff", content=b"x",
            expected_sha256=hashlib.sha256(b"x").hexdigest(),
        )
    assert list(outside.iterdir()) == []



def test_https_is_required_by_default(tmp_path):
    key = Ed25519PrivateKey.generate()
    public = public_key_bytes(key)
    key_id = key_id_for_public_key(public)
    verifier = WorkerCredentialVerifier(
        trusted_public_keys={key_id: public},
        trusted_worker_ids={key_id: WORKER},
        audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    )
    attempt = str(uuid4())
    token = issue_worker_credential(
        worker_id=WORKER, attempt_id=attempt, private_key=key,
        audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    )
    app = FastAPI()
    app.include_router(create_artifact_transfer_router(
        verifier=verifier, authorizer=Authorizer(),
        store=ImmutableAttemptArtifactStore(tmp_path / "private"),
    ), prefix="/v1")
    response = TestClient(app).get(
        f"/v1/attempts/{attempt}/artifacts/snapshot.tar",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "https_required"


def test_authorizer_outage_fails_closed(service):
    client, authorizer, token, _ = service
    attempt = str(uuid4())

    def unavailable(*, worker_id, attempt_id):
        raise RuntimeError("database credentials must not leak")

    authorizer.authorize = unavailable
    response = client.get(
        f"/v1/attempts/{attempt}/artifacts/snapshot.tar",
        headers={"Authorization": f"Bearer {token(attempt)}"},
    )
    assert response.status_code == 503
    assert response.json()["detail"] == "artifact_authorization_unavailable"
    assert "credentials" not in response.text


def test_download_fails_closed_when_receipt_does_not_match(service):
    client, authorizer, token, store = service
    attempt = str(uuid4())
    body = b"stored artifact"
    digest = hashlib.sha256(body).hexdigest()
    store.put(attempt_id=attempt, artifact_name="patch.diff", content=body, expected_sha256=digest)
    authorizer.receipt_allowed = False
    response = client.get(
        f"/v1/attempts/{attempt}/artifacts/patch.diff",
        headers={"Authorization": f"Bearer {token(attempt)}"},
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "artifact_not_found"
    assert authorizer.receipt_calls == [(WORKER, attempt, "patch.diff", digest, len(body))]


def test_download_fails_closed_when_receipt_ledger_is_unavailable(service):
    client, authorizer, token, store = service
    attempt = str(uuid4())
    body = b"stored artifact"
    digest = hashlib.sha256(body).hexdigest()
    store.put(attempt_id=attempt, artifact_name="patch.diff", content=body, expected_sha256=digest)
    def unavailable(**_kwargs):
        raise RuntimeError("private database failure")
    authorizer.verify_receipt = unavailable
    response = client.get(
        f"/v1/attempts/{attempt}/artifacts/patch.diff",
        headers={"Authorization": f"Bearer {token(attempt)}"},
    )
    assert response.status_code == 503
    assert response.json()["detail"] == "artifact_receipt_verification_unavailable"
    assert "private database" not in response.text
