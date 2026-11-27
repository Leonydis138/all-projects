"""Tests for pinned HTTPS worker transport and immutable archive packaging."""
from __future__ import annotations

import hashlib
import json
import tarfile
from contextlib import contextmanager
from pathlib import Path

import pytest

from omnis.validation_artifacts import ValidationArtifact
from omnis.validation_dispatch_publisher import MESSAGE_SCHEMA
from omnis.validation_worker import DockerValidationRunner
from omnis.validation_worker_transport import (
    HTTPSValidationWorkerTransport,
    ValidationWorkerTransportError,
)


TENANT = "00000000-0000-4000-8000-000000000001"
JOB = "00000000-0000-4000-8000-000000000003"
ATTEMPT = "00000000-0000-4000-8000-000000000004"
WORKER = "worker-vm-17"


def envelope(worker=WORKER):
    return {
        "schema": MESSAGE_SCHEMA,
        "tenant_id": TENANT,
        "job_id": JOB,
        "attempt_id": ATTEMPT,
        "worker_id": worker,
        "manifest_sha256": "a" * 64,
    }


class Response:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def iter_bytes(self):
        yield json.dumps(self.payload).encode("utf-8")


class FakeClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    @contextmanager
    def stream(self, method, url, *, data, files):
        self.calls.append((method, url, data, files))
        yield Response(self.payload)

    def close(self):
        pass


def make_artifact(tmp_path: Path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "app.py").write_text("print('safe')\n", encoding="utf-8")
    patch = "diff --git a/app.py b/app.py\n"
    return ValidationArtifact(
        attempt_id=ATTEMPT,
        snapshot_path=snapshot,
        patch=patch,
        source_tree_sha256=DockerValidationRunner._snapshot_digest(snapshot),
        patch_sha256=hashlib.sha256(patch.encode("utf-8")).hexdigest(),
    )


def test_transport_packages_snapshot_and_requires_collector_receipt(tmp_path):
    artifact = make_artifact(tmp_path)
    client = FakeClient({
        "attempt_id": ATTEMPT,
        "worker_id": WORKER,
        "collector_status": "passed",
    })
    transport = HTTPSValidationWorkerTransport(
        worker_id=WORKER,
        endpoint="https://worker.example.test/internal/validation/execute",
        ca_bundle="/unused/ca.pem",
        client_certificate="/unused/client.pem",
        client_private_key="/unused/client-key.pem",
        client=client,
    )
    receipt = transport.execute(queue_message=envelope(), artifact=artifact)
    assert receipt["collector_status"] == "passed"
    method, url, data, files = client.calls[0]
    assert method == "POST"
    assert url.endswith("/internal/validation/execute")
    assert json.loads(data["queue_message"]) == envelope()
    assert data["patch"] == artifact.patch
    filename, archive_file, content_type = files["snapshot_archive"]
    assert filename == "snapshot.tar.gz"
    assert content_type == "application/gzip"
    archive_file.seek(0)
    with tarfile.open(fileobj=archive_file, mode="r:gz") as archive:
        names = archive.getnames()
    assert "snapshot/" in names
    assert "snapshot/app.py" in names


def test_transport_rejects_wrong_worker_and_wrong_artifact_attempt(tmp_path):
    artifact = make_artifact(tmp_path)
    client = FakeClient({
        "attempt_id": ATTEMPT,
        "worker_id": WORKER,
        "collector_status": "passed",
    })
    transport = HTTPSValidationWorkerTransport(
        worker_id=WORKER,
        endpoint="https://worker.example.test/execute",
        ca_bundle="/unused/ca.pem",
        client_certificate="/unused/client.pem",
        client_private_key="/unused/client-key.pem",
        client=client,
    )
    with pytest.raises(ValidationWorkerTransportError, match="another worker"):
        transport.execute(queue_message=envelope("worker-other"), artifact=artifact)
    wrong_artifact = ValidationArtifact(
        attempt_id="00000000-0000-4000-8000-000000000099",
        snapshot_path=artifact.snapshot_path,
        patch=artifact.patch,
        source_tree_sha256=artifact.source_tree_sha256,
        patch_sha256=artifact.patch_sha256,
    )
    with pytest.raises(ValidationWorkerTransportError, match="does not match"):
        transport.execute(queue_message=envelope(), artifact=wrong_artifact)
    assert client.calls == []


def test_transport_rejects_receipt_for_another_attempt(tmp_path):
    artifact = make_artifact(tmp_path)
    client = FakeClient({
        "attempt_id": "00000000-0000-4000-8000-000000000099",
        "worker_id": WORKER,
        "collector_status": "passed",
    })
    transport = HTTPSValidationWorkerTransport(
        worker_id=WORKER,
        endpoint="https://worker.example.test/execute",
        ca_bundle="/unused/ca.pem",
        client_certificate="/unused/client.pem",
        client_private_key="/unused/client-key.pem",
        client=client,
    )
    with pytest.raises(ValidationWorkerTransportError, match="does not confirm"):
        transport.execute(queue_message=envelope(), artifact=artifact)


@pytest.mark.parametrize("endpoint", [
    "http://worker.example.test/execute",
    "https://user:password@worker.example.test/execute",
    "https://worker.example.test/execute?token=secret",
])
def test_transport_rejects_unpinned_or_insecure_endpoint(endpoint):
    with pytest.raises(ValueError, match="HTTPS URL"):
        HTTPSValidationWorkerTransport(
            worker_id=WORKER,
            endpoint=endpoint,
            ca_bundle="/unused/ca.pem",
            client_certificate="/unused/client.pem",
            client_private_key="/unused/client-key.pem",
            client=FakeClient({}),
        )


def test_transport_rejects_snapshot_hardlinks(tmp_path):
    artifact = make_artifact(tmp_path)
    source = artifact.snapshot_path / "app.py"
    hardlink = artifact.snapshot_path / "copy.py"
    hardlink.hardlink_to(source)
    artifact = ValidationArtifact(
        attempt_id=ATTEMPT,
        snapshot_path=artifact.snapshot_path,
        patch=artifact.patch,
        source_tree_sha256=DockerValidationRunner._snapshot_digest(artifact.snapshot_path),
        patch_sha256=artifact.patch_sha256,
    )
    transport = HTTPSValidationWorkerTransport(
        worker_id=WORKER,
        endpoint="https://worker.example.test/execute",
        ca_bundle="/unused/ca.pem",
        client_certificate="/unused/client.pem",
        client_private_key="/unused/client-key.pem",
        client=FakeClient({}),
    )
    with pytest.raises(ValidationWorkerTransportError, match="hard link"):
        transport.execute(queue_message=envelope(), artifact=artifact)
