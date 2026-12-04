"""Authenticated, attempt-scoped HTTP artifact service boundary.

This router is intentionally not mounted by the default API. Deploy it only
behind verified HTTPS termination with a provisioned verifier, an
authorizer backed by the authoritative dispatch ledger, and persistent
private storage. It never trusts tenant/job identifiers from the client.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Protocol
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from .validation_worker_credentials import (
    WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    WorkerCredentialError,
    WorkerCredentialVerifier,
)

_MAX_ARTIFACT_BYTES = 128 * 1024 * 1024
_ARTIFACTS = {"snapshot.tar", "patch.diff"}
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class ArtifactAuthorizationError(ValueError):
    """The worker is not assigned to this active attempt."""


class ArtifactAttemptAuthorizer(Protocol):
    def authorize(self, *, worker_id: str, attempt_id: str) -> bool:
        """Resolve the attempt in the authoritative dispatch ledger."""

    def verify_receipt(
        self, *, worker_id: str, attempt_id: str, artifact_name: str,
        sha256: str, size_bytes: int,
    ) -> bool:
        """Match the stored object to its durable scheduler receipt."""


class ImmutableAttemptArtifactStore:
    """Private local persistent-volume store; objects cannot be overwritten."""

    def __init__(self, root: str | Path, *, max_bytes: int = _MAX_ARTIFACT_BYTES):
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1 <= max_bytes <= _MAX_ARTIFACT_BYTES:
            raise ValueError("max_bytes is outside policy")
        self.root = Path(root)
        self.max_bytes = max_bytes
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.is_symlink() or not self.root.is_dir():
            raise ValueError("artifact root must be a real directory")

    @staticmethod
    def _identity(attempt_id: str, artifact_name: str) -> tuple[str, str]:
        try:
            normalized = str(UUID(attempt_id))
        except (TypeError, ValueError, AttributeError):
            raise ValueError("attempt_id must be a canonical UUID") from None
        if normalized != attempt_id or artifact_name not in _ARTIFACTS:
            raise ValueError("artifact identity is invalid")
        return normalized, artifact_name

    def _open_attempt_directory(self, attempt_id: str, *, create: bool) -> int:
        root_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        root_fd = os.open(self.root, root_flags)
        try:
            if create:
                try:
                    os.mkdir(attempt_id, mode=0o700, dir_fd=root_fd)
                except FileExistsError:
                    pass
            attempt_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
            return os.open(attempt_id, attempt_flags, dir_fd=root_fd)
        finally:
            os.close(root_fd)

    def put(self, *, attempt_id: str, artifact_name: str,
            content: bytes, expected_sha256: str) -> dict:
        attempt, name = self._identity(attempt_id, artifact_name)
        if not isinstance(content, bytes) or not 0 < len(content) <= self.max_bytes:
            raise ValueError("artifact content is empty or exceeds policy")
        digest = hashlib.sha256(content).hexdigest()
        if not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256) or digest != expected_sha256:
            raise ValueError("artifact digest does not match")
        directory_fd = self._open_attempt_directory(attempt, create=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(name, flags, 0o600, dir_fd=directory_fd)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.fsync(directory_fd)
            except BaseException:
                try:
                    os.unlink(name, dir_fd=directory_fd)
                except OSError:
                    pass
                raise
        finally:
            os.close(directory_fd)
        return {"attempt_id": attempt, "artifact_name": name,
                "sha256": digest, "size_bytes": len(content)}

    def get(self, *, attempt_id: str, artifact_name: str) -> tuple[dict, bytes]:
        attempt, name = self._identity(attempt_id, artifact_name)
        directory_fd = self._open_attempt_directory(attempt, create=False)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(name, flags, dir_fd=directory_fd)
            with os.fdopen(fd, "rb") as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size <= 0 or info.st_size > self.max_bytes:
                    raise ValueError("stored artifact is not a bounded regular file")
                content = handle.read(self.max_bytes + 1)
        finally:
            os.close(directory_fd)
        if not 0 < len(content) <= self.max_bytes:
            raise ValueError("stored artifact exceeds policy")
        digest = hashlib.sha256(content).hexdigest()
        return ({"attempt_id": attempt, "artifact_name": name,
                 "sha256": digest, "size_bytes": len(content)}, content)


def create_artifact_transfer_router(*, verifier: WorkerCredentialVerifier,
                                    authorizer: ArtifactAttemptAuthorizer,
                                    store: ImmutableAttemptArtifactStore,
                                    require_https: bool = True) -> APIRouter:
    """Create routes; callers must not mount without a concrete ledger authorizer."""
    if not isinstance(verifier, WorkerCredentialVerifier):
        raise ValueError("dedicated artifact-transfer credential verifier required")
    if not callable(getattr(authorizer, "authorize", None)) or not callable(
        getattr(authorizer, "verify_receipt", None)
    ):
        raise ValueError("dispatch-ledger authorizer with durable receipt verification required")
    if not isinstance(store, ImmutableAttemptArtifactStore):
        raise ValueError("persistent immutable artifact store required")
    if not isinstance(require_https, bool):
        raise ValueError("require_https must be boolean")
    if verifier.audience != WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE:
        raise ValueError("artifact service requires the dedicated transfer credential audience")

    router = APIRouter()

    async def authenticated_worker(request: Request, attempt_id: str) -> str:
        if require_https and request.url.scheme != "https":
            raise HTTPException(status_code=400, detail="https_required")
        authorization = request.headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token or token != token.strip() or " " in token:
            raise HTTPException(status_code=401, detail="worker_credential_required")
        try:
            worker_id = verifier.verify(token, expected_attempt_id=attempt_id)
        except WorkerCredentialError as exc:
            raise HTTPException(status_code=401, detail="worker_credential_invalid") from exc
        try:
            allowed = await run_in_threadpool(
                authorizer.authorize, worker_id=worker_id, attempt_id=attempt_id
            )
        except Exception:
            raise HTTPException(status_code=503, detail="artifact_authorization_unavailable") from None
        if allowed is not True:
            raise HTTPException(status_code=403, detail="worker_attempt_forbidden")
        return worker_id

    @router.put("/attempts/{attempt_id}/artifacts/{artifact_name}")
    async def upload_artifact(attempt_id: str, artifact_name: str, request: Request):
        await authenticated_worker(request, attempt_id)
        if artifact_name not in _ARTIFACTS:
            raise HTTPException(status_code=404, detail="artifact_not_found")
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/octet-stream":
            raise HTTPException(status_code=415, detail="application_octet_stream_required")
        encoding = request.headers.get("content-encoding", "identity").strip().lower()
        if encoding not in {"", "identity"}:
            raise HTTPException(status_code=415, detail="content_encoding_not_supported")
        length = request.headers.get("content-length")
        declared_length = None
        if length is not None:
            if not re.fullmatch(r"[0-9]{1,12}", length):
                raise HTTPException(status_code=400, detail="content_length_invalid")
            declared_length = int(length)
            if declared_length > store.max_bytes:
                raise HTTPException(status_code=413, detail="artifact_too_large")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > store.max_bytes:
                raise HTTPException(status_code=413, detail="artifact_too_large")
        if declared_length is not None and len(body) != declared_length:
            raise HTTPException(status_code=400, detail="content_length_mismatch")
        declared = request.headers.get("x-omnis-artifact-sha256", "")
        try:
            receipt = await run_in_threadpool(
                store.put, attempt_id=attempt_id, artifact_name=artifact_name,
                content=bytes(body), expected_sha256=declared,
            )
        except FileExistsError:
            raise HTTPException(status_code=409, detail="artifact_already_exists") from None
        except (ValueError, OSError):
            raise HTTPException(status_code=422, detail="artifact_rejected") from None
        return Response(
            content=json.dumps(receipt, sort_keys=True, separators=(",", ":")),
            status_code=201, media_type="application/json",
        )

    @router.get("/attempts/{attempt_id}/artifacts/{artifact_name}")
    async def download_artifact(attempt_id: str, artifact_name: str, request: Request):
        worker_id = await authenticated_worker(request, attempt_id)
        if artifact_name not in _ARTIFACTS:
            raise HTTPException(status_code=404, detail="artifact_not_found")
        try:
            receipt, content = await run_in_threadpool(
                store.get, attempt_id=attempt_id, artifact_name=artifact_name
            )
        except (FileNotFoundError, ValueError, OSError):
            raise HTTPException(status_code=404, detail="artifact_not_found") from None
        try:
            receipt_valid = await run_in_threadpool(
                authorizer.verify_receipt,
                worker_id=worker_id,
                attempt_id=attempt_id,
                artifact_name=artifact_name,
                sha256=receipt["sha256"],
                size_bytes=receipt["size_bytes"],
            )
        except Exception:
            raise HTTPException(status_code=503, detail="artifact_receipt_verification_unavailable") from None
        if receipt_valid is not True:
            raise HTTPException(status_code=404, detail="artifact_not_found")
        return Response(
            content=content, media_type="application/octet-stream",
            headers={
                "X-OMNIS-Attempt-ID": receipt["attempt_id"],
                "X-OMNIS-Artifact-Name": receipt["artifact_name"],
                "X-OMNIS-Artifact-SHA256": receipt["sha256"],
                "X-OMNIS-Artifact-Size": str(receipt["size_bytes"]),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return router
