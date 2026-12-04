from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
from omnis.validation_artifact_service import ImmutableAttemptArtifactStore
from omnis.validation_scheduler_artifact_credentials import (
    SchedulerArtifactUploadCredentialVerifier,
    issue_scheduler_artifact_upload_credential,
)
from omnis.validation_scheduler_artifact_service import create_scheduler_artifact_upload_router


SCHEDULER = "scheduler-primary"
WORKER = "worker-vm-17"


class UploadAuthorizer:
    def __init__(self):
        self.consumed = set()

    def consume(self, *, claims, artifact_name):
        key = (claims.token_id, claims.attempt_id, claims.worker_id, artifact_name)
        if key in self.consumed:
            return False
        self.consumed.add(key)
        return True


def make_service(tmp_path):
    private = Ed25519PrivateKey.generate()
    public = public_key_bytes(private)
    key_id = key_id_for_public_key(public)
    verifier = SchedulerArtifactUploadCredentialVerifier(
        trusted_public_keys={key_id: public},
        trusted_scheduler_ids={key_id: SCHEDULER},
    )
    authorizer = UploadAuthorizer()
    store = ImmutableAttemptArtifactStore(tmp_path / "scheduler-artifacts", max_bytes=1024)
    app = FastAPI()
    app.include_router(
        create_scheduler_artifact_upload_router(
            verifier=verifier, authorizer=authorizer, store=store, require_https=False
        ),
        prefix="/v1",
    )
    return TestClient(app), private, authorizer, store


def test_scheduler_can_upload_both_artifacts_to_exact_prepared_attempt(tmp_path):
    client, private, authorizer, _ = make_service(tmp_path)
    attempt = str(uuid4())
    token = issue_scheduler_artifact_upload_credential(
        scheduler_id=SCHEDULER,
        worker_id=WORKER,
        attempt_id=attempt,
        private_key=private,
    )
    for name, body in (("snapshot.tar", b"snapshot"), ("patch.diff", b"diff")):
        response = client.put(
            f"/v1/scheduler/attempts/{attempt}/artifacts/{name}",
            content=body,
            headers={
                "Authorization": f"Bearer {token}",
                "X-Omnis-Worker-ID": WORKER,
                "Content-Type": "application/octet-stream",
                "X-Omnis-Artifact-SHA256": hashlib.sha256(body).hexdigest(),
            },
        )
        assert response.status_code == 201
        assert response.json() == {
            "attempt_id": attempt,
            "artifact_name": name,
            "sha256": hashlib.sha256(body).hexdigest(),
            "size_bytes": len(body),
        }
    assert len(authorizer.consumed) == 2


def test_scheduler_upload_rejects_wrong_worker_and_attempt(tmp_path):
    client, private, _, _ = make_service(tmp_path)
    attempt = str(uuid4())
    token = issue_scheduler_artifact_upload_credential(
        scheduler_id=SCHEDULER,
        worker_id=WORKER,
        attempt_id=attempt,
        private_key=private,
    )
    response = client.put(
        f"/v1/scheduler/attempts/{attempt}/artifacts/snapshot.tar",
        content=b"snapshot",
        headers={
            "Authorization": f"Bearer {token}",
            "X-Omnis-Worker-ID": "other-worker",
            "Content-Type": "application/octet-stream",
            "X-Omnis-Artifact-SHA256": hashlib.sha256(b"snapshot").hexdigest(),
        },
    )
    assert response.status_code == 401
    other_attempt = str(uuid4())
    response = client.put(
        f"/v1/scheduler/attempts/{other_attempt}/artifacts/snapshot.tar",
        content=b"snapshot",
        headers={
            "Authorization": f"Bearer {token}",
            "X-Omnis-Worker-ID": WORKER,
            "Content-Type": "application/octet-stream",
            "X-Omnis-Artifact-SHA256": hashlib.sha256(b"snapshot").hexdigest(),
        },
    )
    assert response.status_code == 401


def test_scheduler_upload_requires_https_by_default(tmp_path):
    client, private, _, _ = make_service(tmp_path)
    # The test service opts out of HTTPS for TestClient; production default is
    # asserted by constructing the router without that override.
    from omnis.validation_scheduler_artifact_credentials import SchedulerArtifactUploadCredentialVerifier
    public = public_key_bytes(private)
    key_id = key_id_for_public_key(public)
    verifier = SchedulerArtifactUploadCredentialVerifier(
        trusted_public_keys={key_id: public},
        trusted_scheduler_ids={key_id: SCHEDULER},
    )
    app = FastAPI()
    app.include_router(
        create_scheduler_artifact_upload_router(
            verifier=verifier,
            authorizer=UploadAuthorizer(),
            store=ImmutableAttemptArtifactStore(tmp_path / "https-artifacts"),
        ),
        prefix="/v1",
    )
    attempt = str(uuid4())
    token = issue_scheduler_artifact_upload_credential(
        scheduler_id=SCHEDULER,
        worker_id=WORKER,
        attempt_id=attempt,
        private_key=private,
    )
    response = TestClient(app).put(
        f"/v1/scheduler/attempts/{attempt}/artifacts/snapshot.tar",
        content=b"snapshot",
        headers={
            "Authorization": f"Bearer {token}",
            "X-Omnis-Worker-ID": WORKER,
            "Content-Type": "application/octet-stream",
            "X-Omnis-Artifact-SHA256": hashlib.sha256(b"snapshot").hexdigest(),
        },
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "https_required"
