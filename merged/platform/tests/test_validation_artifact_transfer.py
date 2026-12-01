from __future__ import annotations

import hashlib
from uuid import uuid4

import pytest

from omnis.validation_artifact_transfer import (
    ArtifactTransferError,
    ArtifactTransferReceipt,
    VerifiedArtifactTransfer,
)


class MemoryBackend:
    def __init__(self):
        self.objects = {}

    def put(self, *, attempt_id, artifact_name, content, sha256, bearer_token):
        assert bearer_token == "short-lived-token"
        self.objects[(attempt_id, artifact_name)] = content
        return ArtifactTransferReceipt(attempt_id, artifact_name, sha256, len(content))

    def get(self, *, attempt_id, artifact_name, bearer_token):
        assert bearer_token == "short-lived-token"
        content = self.objects[(attempt_id, artifact_name)]
        return (ArtifactTransferReceipt(attempt_id, artifact_name,
                hashlib.sha256(content).hexdigest(), len(content)), content)


def test_transfer_round_trip_is_attempt_bound_and_digest_verified():
    backend = MemoryBackend()
    transfer = VerifiedArtifactTransfer(backend)
    attempt = str(uuid4())
    content = b"opaque archive bytes"
    digest = hashlib.sha256(content).hexdigest()
    receipt = transfer.upload(attempt_id=attempt, artifact_name="snapshot.tar",
                              content=content, bearer_token="short-lived-token",
                              expected_sha256=digest)
    assert receipt.sha256 == digest
    assert transfer.download(attempt_id=attempt, artifact_name="snapshot.tar",
                              bearer_token="short-lived-token", expected_sha256=digest) == content


def test_upload_rejects_wrong_manifest_digest_before_backend_call():
    backend = MemoryBackend()
    transfer = VerifiedArtifactTransfer(backend)
    with pytest.raises(ArtifactTransferError, match="digest"):
        transfer.upload(attempt_id=str(uuid4()), artifact_name="patch.diff",
                        content=b"patch", bearer_token="short-lived-token",
                        expected_sha256="0" * 64)
    assert backend.objects == {}


def test_download_rejects_cross_attempt_and_wrong_expected_digest():
    backend = MemoryBackend()
    transfer = VerifiedArtifactTransfer(backend)
    attempt = str(uuid4())
    content = b"snapshot"
    digest = hashlib.sha256(content).hexdigest()
    transfer.upload(attempt_id=attempt, artifact_name="snapshot.tar", content=content,
                    bearer_token="short-lived-token", expected_sha256=digest)
    with pytest.raises(KeyError):
        transfer.download(attempt_id=str(uuid4()), artifact_name="snapshot.tar",
                          bearer_token="short-lived-token", expected_sha256=digest)
    with pytest.raises(ArtifactTransferError, match="manifest"):
        transfer.download(attempt_id=attempt, artifact_name="snapshot.tar",
                          bearer_token="short-lived-token", expected_sha256="f" * 64)


@pytest.mark.parametrize("name", ["../snapshot.tar", "/tmp/x", "metadata.json", ""])
def test_transfer_rejects_unapproved_artifact_names(name):
    with pytest.raises(ArtifactTransferError, match="artifact_name"):
        VerifiedArtifactTransfer(MemoryBackend()).upload(
            attempt_id=str(uuid4()), artifact_name=name, content=b"x",
            bearer_token="short-lived-token", expected_sha256=hashlib.sha256(b"x").hexdigest())


def test_transfer_rejects_noncanonical_attempt_uuid_and_oversized_payload():
    with pytest.raises(ArtifactTransferError, match="canonical UUID"):
        VerifiedArtifactTransfer(MemoryBackend()).upload(
            attempt_id=str(uuid4()).upper(), artifact_name="patch.diff", content=b"x",
            bearer_token="short-lived-token", expected_sha256=hashlib.sha256(b"x").hexdigest())
    with pytest.raises(ValueError, match="max_bytes"):
        VerifiedArtifactTransfer(MemoryBackend(), max_bytes=128 * 1024 * 1024 + 1)

class BooleanSizeReceiptBackend:
    """Simulates an untrusted backend using bool for a one-byte size field."""

    def __init__(self, content: bytes):
        self.content = content

    def put(self, *, attempt_id, artifact_name, content, sha256, bearer_token):
        return ArtifactTransferReceipt(attempt_id, artifact_name, sha256, True)

    def get(self, *, attempt_id, artifact_name, bearer_token):
        digest = hashlib.sha256(self.content).hexdigest()
        return ArtifactTransferReceipt(attempt_id, artifact_name, digest, True), self.content


@pytest.mark.parametrize("operation", ["upload", "download"])
def test_transfer_rejects_boolean_size_in_backend_receipt(operation):
    content = b"x"
    digest = hashlib.sha256(content).hexdigest()
    attempt = str(uuid4())
    transfer = VerifiedArtifactTransfer(BooleanSizeReceiptBackend(content))

    with pytest.raises(ArtifactTransferError, match="receipt fields are malformed"):
        if operation == "upload":
            transfer.upload(
                attempt_id=attempt,
                artifact_name="patch.diff",
                content=content,
                bearer_token="short-lived-token",
                expected_sha256=digest,
            )
        else:
            transfer.download(
                attempt_id=attempt,
                artifact_name="patch.diff",
                bearer_token="short-lived-token",
                expected_sha256=digest,
            )

