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
    with pytest.raises(ArtifactTransferError, match="backend download failed"):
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


class MalformedReceiptBackend:
    """Simulates an untrusted backend returning incorrectly typed receipt fields."""

    def __init__(self, field: str, invalid_value: object, content: bytes):
        self.field = field
        self.invalid_value = invalid_value
        self.content = content

    def _receipt(self, attempt_id: str, artifact_name: str, sha256: str):
        fields = {
            "attempt_id": attempt_id,
            "artifact_name": artifact_name,
            "sha256": sha256,
            "size_bytes": len(self.content),
        }
        fields[self.field] = self.invalid_value
        return ArtifactTransferReceipt(**fields)

    def put(self, *, attempt_id, artifact_name, content, sha256, bearer_token):
        return self._receipt(attempt_id, artifact_name, sha256)

    def get(self, *, attempt_id, artifact_name, bearer_token):
        digest = hashlib.sha256(self.content).hexdigest()
        return self._receipt(attempt_id, artifact_name, digest), self.content


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("attempt_id", 1),
        ("artifact_name", None),
        ("sha256", b"0" * 64),
        ("size_bytes", True),
        ("size_bytes", 1.0),
        ("size_bytes", "1"),
    ],
)
@pytest.mark.parametrize("operation", ["upload", "download"])
def test_transfer_rejects_malformed_backend_receipt_field_types(
    field, invalid_value, operation
):
    content = b"x"
    digest = hashlib.sha256(content).hexdigest()
    attempt = str(uuid4())
    backend = MalformedReceiptBackend(field, invalid_value, content)
    transfer = VerifiedArtifactTransfer(backend)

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


class WrongReceiptTypeBackend:
    """Simulates an untrusted backend returning a mapping instead of a receipt."""

    def __init__(self, content: bytes):
        self.content = content

    def put(self, *, attempt_id, artifact_name, content, sha256, bearer_token):
        return {
            "attempt_id": attempt_id,
            "artifact_name": artifact_name,
            "sha256": sha256,
            "size_bytes": len(content),
        }

    def get(self, *, attempt_id, artifact_name, bearer_token):
        digest = hashlib.sha256(self.content).hexdigest()
        return (
            {
                "attempt_id": attempt_id,
                "artifact_name": artifact_name,
                "sha256": digest,
                "size_bytes": len(self.content),
            },
            self.content,
        )


@pytest.mark.parametrize("operation", ["upload", "download"])
def test_transfer_rejects_backend_result_that_is_not_a_receipt_instance(operation):
    content = b"x"
    digest = hashlib.sha256(content).hexdigest()
    attempt = str(uuid4())
    transfer = VerifiedArtifactTransfer(WrongReceiptTypeBackend(content))

    with pytest.raises(ArtifactTransferError, match="invalid receipt"):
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



class MalformedDownloadEnvelopeBackend:
    def __init__(self, response):
        self.response = response

    def put(self, *, attempt_id, artifact_name, content, sha256, bearer_token):
        raise AssertionError("upload is not part of this test")

    def get(self, *, attempt_id, artifact_name, bearer_token):
        return self.response


@pytest.mark.parametrize("shape", ["none", "list", "one_item", "three_items"])
def test_download_rejects_malformed_backend_response_envelope(shape):
    content = b"snapshot"
    digest = hashlib.sha256(content).hexdigest()
    attempt = str(uuid4())
    receipt = ArtifactTransferReceipt(attempt, "snapshot.tar", digest, len(content))
    responses = {
        "none": None,
        "list": [receipt, content],
        "one_item": (receipt,),
        "three_items": (receipt, content, b"unexpected"),
    }
    transfer = VerifiedArtifactTransfer(MalformedDownloadEnvelopeBackend(responses[shape]))

    with pytest.raises(ArtifactTransferError, match="malformed download response"):
        transfer.download(
            attempt_id=attempt,
            artifact_name="snapshot.tar",
            bearer_token="short-lived-token",
            expected_sha256=digest,
        )


def test_download_sanitizes_unexpected_backend_exceptions():
    class ExplodingBackend(MalformedDownloadEnvelopeBackend):
        def get(self, *, attempt_id, artifact_name, bearer_token):
            raise RuntimeError("upstream credential=do-not-leak")

    transfer = VerifiedArtifactTransfer(ExplodingBackend(None))
    with pytest.raises(ArtifactTransferError, match="backend download failed") as error:
        transfer.download(
            attempt_id=str(uuid4()),
            artifact_name="patch.diff",
            bearer_token="short-lived-token",
            expected_sha256=hashlib.sha256(b"patch").hexdigest(),
        )
    assert "do-not-leak" not in str(error.value)
    assert error.value.__cause__ is None



class ExplodingUploadBackend:
    def put(self, *, attempt_id, artifact_name, content, sha256, bearer_token):
        raise RuntimeError("upstream credential=do-not-leak")

    def get(self, *, attempt_id, artifact_name, bearer_token):
        raise AssertionError("download is not part of this test")


def test_upload_sanitizes_unexpected_backend_exceptions():
    content = b"patch"
    transfer = VerifiedArtifactTransfer(ExplodingUploadBackend())
    with pytest.raises(ArtifactTransferError, match="backend upload failed") as error:
        transfer.upload(
            attempt_id=str(uuid4()),
            artifact_name="patch.diff",
            content=content,
            bearer_token="short-lived-token",
            expected_sha256=hashlib.sha256(content).hexdigest(),
        )
    assert "do-not-leak" not in str(error.value)
    assert error.value.__cause__ is None


class RejectedUploadBackend(ExplodingUploadBackend):
    def put(self, *, attempt_id, artifact_name, content, sha256, bearer_token):
        raise ArtifactTransferError("remote upload policy rejected artifact")


def test_upload_preserves_typed_backend_transfer_errors():
    content = b"patch"
    transfer = VerifiedArtifactTransfer(RejectedUploadBackend())
    with pytest.raises(ArtifactTransferError, match="remote upload policy rejected artifact") as error:
        transfer.upload(
            attempt_id=str(uuid4()),
            artifact_name="patch.diff",
            content=content,
            bearer_token="short-lived-token",
            expected_sha256=hashlib.sha256(content).hexdigest(),
        )
    assert str(error.value) == "remote upload policy rejected artifact"


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, SystemExit])
def test_upload_does_not_swallow_process_level_interruptions(interruption):
    class InterruptingUploadBackend(ExplodingUploadBackend):
        def put(self, *, attempt_id, artifact_name, content, sha256, bearer_token):
            raise interruption()

    content = b"patch"
    transfer = VerifiedArtifactTransfer(InterruptingUploadBackend())
    with pytest.raises(interruption):
        transfer.upload(
            attempt_id=str(uuid4()),
            artifact_name="patch.diff",
            content=content,
            bearer_token="short-lived-token",
            expected_sha256=hashlib.sha256(content).hexdigest(),
        )
