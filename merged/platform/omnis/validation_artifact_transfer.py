"""Attempt-bound artifact transfer contracts and strict content verification.

This module deliberately defines a provider-neutral boundary. Deployments must
supply an authenticated transport implementation; no shared filesystem or
cloud provider is assumed by the protocol.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MAX_ARTIFACT_BYTES = 128 * 1024 * 1024


class ArtifactTransferError(ValueError):
    """Artifact transfer failed validation or transport requirements."""


@dataclass(frozen=True, slots=True)
class ArtifactTransferReceipt:
    attempt_id: str
    artifact_name: str
    sha256: str
    size_bytes: int


class ArtifactTransferBackend(Protocol):
    """Authenticated backend contract; implementations must enforce TLS/auth."""

    def put(self, *, attempt_id: str, artifact_name: str, content: bytes,
            sha256: str, bearer_token: str) -> ArtifactTransferReceipt: ...

    def get(self, *, attempt_id: str, artifact_name: str,
            bearer_token: str) -> tuple[ArtifactTransferReceipt, bytes]: ...


class VerifiedArtifactTransfer:
    """Validates identity, size and SHA-256 on both sides of a remote handoff."""

    def __init__(self, backend: ArtifactTransferBackend, *, max_bytes: int = _MAX_ARTIFACT_BYTES):
        if not callable(getattr(backend, "put", None)) or not callable(getattr(backend, "get", None)):
            raise ValueError("artifact backend must implement put and get")
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1 <= max_bytes <= _MAX_ARTIFACT_BYTES:
            raise ValueError("max_bytes must be between 1 byte and 128 MiB")
        self.backend = backend
        self.max_bytes = max_bytes

    @staticmethod
    def _attempt(attempt_id: str) -> str:
        try:
            normalized = str(UUID(attempt_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ArtifactTransferError("attempt_id must be a canonical UUID") from exc
        if normalized != attempt_id:
            raise ArtifactTransferError("attempt_id must be a canonical UUID")
        return normalized

    @staticmethod
    def _name(name: str) -> str:
        if not isinstance(name, str) or name not in {"snapshot.tar", "patch.diff"}:
            raise ArtifactTransferError("artifact_name is not an allowed artifact")
        return name

    @staticmethod
    def _token(token: str) -> str:
        if not isinstance(token, str) or not token or len(token) > 8192 or any(c.isspace() for c in token):
            raise ArtifactTransferError("short-lived transfer credential is malformed")
        return token

    def upload(self, *, attempt_id: str, artifact_name: str, content: bytes,
               bearer_token: str, expected_sha256: str) -> ArtifactTransferReceipt:
        attempt = self._attempt(attempt_id)
        name = self._name(artifact_name)
        token = self._token(bearer_token)
        if not isinstance(content, bytes) or not 0 < len(content) <= self.max_bytes:
            raise ArtifactTransferError("artifact content is empty or exceeds the configured limit")
        digest = hashlib.sha256(content).hexdigest()
        if not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256) or digest != expected_sha256:
            raise ArtifactTransferError("upload content digest does not match the signed manifest")
        try:
            receipt = self.backend.put(
                attempt_id=attempt,
                artifact_name=name,
                content=content,
                sha256=digest,
                bearer_token=token,
            )
        except ArtifactTransferError:
            raise
        except Exception:
            # Keep provider exception text and credentials out of callers/logs.
            raise ArtifactTransferError("artifact backend upload failed") from None
        self._validate_receipt(receipt, attempt, name, digest, len(content))
        return receipt

    def download(self, *, attempt_id: str, artifact_name: str,
                  bearer_token: str, expected_sha256: str) -> bytes:
        attempt = self._attempt(attempt_id)
        name = self._name(artifact_name)
        token = self._token(bearer_token)
        if not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256):
            raise ArtifactTransferError("expected digest must be a lowercase SHA-256 hex value")
        try:
            response = self.backend.get(
                attempt_id=attempt, artifact_name=name, bearer_token=token
            )
        except ArtifactTransferError:
            raise
        except Exception:
            # Do not expose transport/backend exception text across the
            # artifact boundary; implementations should log sanitized IDs.
            raise ArtifactTransferError("artifact backend download failed") from None
        if not isinstance(response, tuple) or len(response) != 2:
            raise ArtifactTransferError(
                "transfer backend returned a malformed download response"
            )
        receipt, content = response
        if not isinstance(content, bytes) or not 0 < len(content) <= self.max_bytes:
            raise ArtifactTransferError("downloaded artifact is empty or exceeds the configured limit")
        digest = hashlib.sha256(content).hexdigest()
        self._validate_receipt(receipt, attempt, name, digest, len(content))
        if digest != expected_sha256:
            raise ArtifactTransferError("downloaded artifact digest differs from the signed manifest")
        return content

    @staticmethod
    def _validate_receipt(receipt: ArtifactTransferReceipt, attempt: str, name: str,
                          digest: str, size: int) -> None:
        if not isinstance(receipt, ArtifactTransferReceipt):
            raise ArtifactTransferError("transfer backend returned an invalid receipt")
        if (
            not isinstance(receipt.attempt_id, str)
            or not isinstance(receipt.artifact_name, str)
            or not isinstance(receipt.sha256, str)
            or type(receipt.size_bytes) is not int
        ):
            raise ArtifactTransferError("transfer receipt fields are malformed")
        if (receipt.attempt_id != attempt or receipt.artifact_name != name
                or receipt.sha256 != digest or receipt.size_bytes != size):
            raise ArtifactTransferError("transfer receipt identity, digest or size mismatch")
