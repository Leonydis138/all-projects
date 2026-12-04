"""Tests for the concrete scheduler-to-artifact-service uploader."""
from __future__ import annotations

import hashlib
import json
import tarfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
from omnis.validation_scheduler_artifact_credentials import (
    SchedulerArtifactUploadCredentialVerifier,
)
from omnis.validation_scheduler_artifact_upload import SchedulerArtifactUploadClient
from omnis.validation_scheduler_artifact_uploader import (
    SchedulerArtifactUploader,
    SchedulerArtifactUploaderConfigurationError,
)


class Response:
    status = 201

    def __init__(self, content):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, limit=-1):
        return self.content[:limit]


class Opener:
    def __init__(self):
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        body = request.data
        attempt, name = request.full_url.split("/v1/scheduler/attempts/", 1)[1].split("/artifacts/")
        receipt = {
            "attempt_id": attempt,
            "artifact_name": name,
            "sha256": hashlib.sha256(body).hexdigest(),
            "size_bytes": len(body),
        }
        return Response(json.dumps(receipt).encode())


def make_uploader():
    artifact_key = Ed25519PrivateKey.generate()
    manifest_key = Ed25519PrivateKey.generate()
    opener = Opener()
    client = SchedulerArtifactUploadClient(
        base_url="https://artifacts.example", opener=opener
    )
    uploader = SchedulerArtifactUploader(
        scheduler_id="scheduler-control-01",
        private_key=artifact_key,
        manifest_private_key=manifest_key,
        client=client,
    )
    return uploader, artifact_key, opener


def test_uploader_archives_snapshot_and_uploads_both_artifacts(tmp_path):
    uploader, artifact_key, opener = make_uploader()
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "app.py").write_text("print('safe')\n", encoding="utf-8")
    nested = snapshot / "src"
    nested.mkdir()
    (nested / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    attempt = "c0a80101-0000-4000-8000-000000000001"
    artifact = type("Artifact", (), {
        "attempt_id": attempt,
        "snapshot_path": snapshot,
        "patch": "diff --git a/app.py b/app.py\n",
    })()
    manifest = {"payload": {"attempt_id": attempt, "audience": "worker-vm-17"}}
    receipts = uploader(
        attempt_id=attempt,
        worker_id="worker-vm-17",
        artifact=artifact,
        prepared={"attempt_id": attempt, "worker_id": "worker-vm-17", "state": "prepared"},
        signed_manifest=manifest,
    )
    assert set(receipts) == {"snapshot.tar", "patch.diff"}
    assert len(opener.requests) == 2
    with tarfile.open(fileobj=__import__("io").BytesIO(opener.requests[0].data)) as archive:
        assert archive.extractfile("app.py").read() == b"print('safe')\n"
        assert archive.extractfile("src/module.py").read() == b"VALUE = 1\n"
    token = opener.requests[0].get_header("Authorization").removeprefix("Bearer ")
    public = public_key_bytes(artifact_key)
    key_id = key_id_for_public_key(public)
    verifier = SchedulerArtifactUploadCredentialVerifier(
        trusted_public_keys={key_id: public},
        trusted_scheduler_ids={key_id: "scheduler-control-01"},
    )
    claims = verifier.verify(
        token, expected_attempt_id=attempt, expected_worker_id="worker-vm-17"
    )
    assert claims.scheduler_id == "scheduler-control-01"


def test_uploader_rejects_identity_mismatch_before_network_io(tmp_path):
    uploader, _, opener = make_uploader()
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    artifact = type("Artifact", (), {
        "attempt_id": "c0a80101-0000-4000-8000-000000000001",
        "snapshot_path": snapshot,
        "patch": "diff",
    })()
    with pytest.raises(SchedulerArtifactUploaderConfigurationError, match="identities"):
        uploader(
            attempt_id=artifact.attempt_id,
            worker_id="worker-vm-17",
            artifact=artifact,
            prepared={"attempt_id": artifact.attempt_id, "worker_id": "other", "state": "prepared"},
            signed_manifest={"payload": {"attempt_id": artifact.attempt_id, "audience": "worker-vm-17"}},
        )
    assert opener.requests == []


def test_uploader_rejects_symlinked_snapshot_entries(tmp_path):
    uploader, _, opener = make_uploader()
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    target = tmp_path / "target"
    target.write_text("not allowed")
    (snapshot / "linked").symlink_to(target)
    artifact = type("Artifact", (), {
        "attempt_id": "c0a80101-0000-4000-8000-000000000001",
        "snapshot_path": snapshot,
        "patch": "diff",
    })()
    with pytest.raises(SchedulerArtifactUploaderConfigurationError, match="symlink"):
        uploader(
            attempt_id=artifact.attempt_id,
            worker_id="worker-vm-17",
            artifact=artifact,
            prepared={"attempt_id": artifact.attempt_id, "worker_id": "worker-vm-17", "state": "prepared"},
            signed_manifest={"payload": {"attempt_id": artifact.attempt_id, "audience": "worker-vm-17"}},
        )
    assert opener.requests == []


def test_uploader_requires_separate_manifest_and_upload_keys():
    key = Ed25519PrivateKey.generate()
    client = SchedulerArtifactUploadClient(base_url="https://artifacts.example", opener=Opener())
    with pytest.raises(SchedulerArtifactUploaderConfigurationError, match="distinct"):
        SchedulerArtifactUploader(
            scheduler_id="scheduler-control-01",
            private_key=key,
            manifest_private_key=key,
            client=client,
        )
