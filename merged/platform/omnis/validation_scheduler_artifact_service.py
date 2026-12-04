"""Prepared-attempt scheduler ingress for immutable validation artifacts.

This boundary is separate from worker artifact download credentials. Each
scheduler credential is bound to one attempt/worker and may upload each of the
two named artifacts once. The database authorization operation atomically
checks prepared state and consumes the token/artifact pair.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Protocol
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from .validation_artifact_service import ImmutableAttemptArtifactStore
from .validation_scheduler_artifact_credentials import (
    SchedulerArtifactUploadClaims,
    SchedulerArtifactUploadCredentialVerifier,
    SchedulerArtifactCredentialError,
)

_ARTIFACTS = frozenset({"snapshot.tar", "patch.diff"})


class SchedulerArtifactUploadAuthorizer(Protocol):
    def consume(
        self, *, claims: SchedulerArtifactUploadClaims, artifact_name: str
    ) -> bool:
        """Atomically authorize a prepared attempt and consume one artifact slot."""


class PostgresSchedulerArtifactUploadAuthorizer:
    """Use the narrow SECURITY DEFINER function via the artifact-service role."""

    def __init__(self, *, connect_factory: Any) -> None:
        if not callable(connect_factory):
            raise ValueError("artifact service connection factory is required")
        self.connect_factory = connect_factory

    def consume(
        self, *, claims: SchedulerArtifactUploadClaims, artifact_name: str
    ) -> bool:
        if artifact_name not in _ARTIFACTS:
            return False
        with self.connect_factory() as db:
            row = db.execute(
                "SELECT omnis.consume_validation_scheduler_artifact_upload(%s, %s, %s, %s, %s)",
                (
                    claims.token_id,
                    claims.attempt_id,
                    claims.worker_id,
                    artifact_name,
                    claims.expires_at,
                ),
            ).fetchone()
        return bool(row and row[0] is True)


def create_scheduler_artifact_upload_router(
    *,
    verifier: SchedulerArtifactUploadCredentialVerifier,
    authorizer: SchedulerArtifactUploadAuthorizer,
    store: ImmutableAttemptArtifactStore,
    require_https: bool = True,
) -> APIRouter:
    """Create a scheduler-only PUT route under /scheduler/attempts.

    Mount at /v1. Do not mount the worker router at the same subpath.
    """
    if not isinstance(verifier, SchedulerArtifactUploadCredentialVerifier):
        raise ValueError("scheduler-specific credential verifier is required")
    if not callable(getattr(authorizer, "consume", None)):
        raise ValueError("atomic prepared-attempt upload authorizer is required")
    if not isinstance(store, ImmutableAttemptArtifactStore):
        raise ValueError("immutable artifact store is required")
    if not isinstance(require_https, bool):
        raise ValueError("require_https must be boolean")

    router = APIRouter()

    @router.put("/scheduler/attempts/{attempt_id}/artifacts/{artifact_name}")
    async def upload_artifact(attempt_id: str, artifact_name: str, request: Request):
        if require_https and request.url.scheme != "https":
            raise HTTPException(status_code=400, detail="https_required")
        try:
            normalized = str(UUID(attempt_id))
        except (TypeError, ValueError, AttributeError):
            raise HTTPException(status_code=404, detail="artifact_not_found") from None
        if normalized != attempt_id or artifact_name not in _ARTIFACTS:
            raise HTTPException(status_code=404, detail="artifact_not_found")

        authorization = request.headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token or token != token.strip() or any(c.isspace() for c in token):
            raise HTTPException(status_code=401, detail="scheduler_credential_required")
        worker_id = request.headers.get("x-omnis-worker-id", "")
        try:
            claims = await run_in_threadpool(
                verifier.verify,
                token,
                expected_attempt_id=attempt_id,
                expected_worker_id=worker_id,
            )
        except SchedulerArtifactCredentialError:
            raise HTTPException(status_code=401, detail="scheduler_credential_invalid") from None

        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/octet-stream":
            raise HTTPException(status_code=415, detail="application_octet_stream_required")
        if request.headers.get("content-encoding", "identity").strip().lower() not in {"", "identity"}:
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

        expected_digest = request.headers.get("x-omnis-artifact-sha256", "")
        if not re.fullmatch(r"[0-9a-f]{64}", expected_digest) or not body:
            raise HTTPException(status_code=422, detail="artifact_rejected")
        if hashlib.sha256(body).hexdigest() != expected_digest:
            raise HTTPException(status_code=422, detail="artifact_rejected")

        try:
            allowed = await run_in_threadpool(
                authorizer.consume, claims=claims, artifact_name=artifact_name
            )
        except Exception:
            raise HTTPException(status_code=503, detail="scheduler_artifact_authorization_unavailable") from None
        if allowed is not True:
            raise HTTPException(status_code=403, detail="prepared_attempt_upload_forbidden")

        try:
            receipt = await run_in_threadpool(
                store.put,
                attempt_id=attempt_id,
                artifact_name=artifact_name,
                content=bytes(body),
                expected_sha256=expected_digest,
            )
        except FileExistsError:
            raise HTTPException(status_code=409, detail="artifact_already_exists") from None
        except (ValueError, OSError):
            raise HTTPException(status_code=422, detail="artifact_rejected") from None
        return Response(
            content=json.dumps(receipt, sort_keys=True, separators=(",", ":")),
            status_code=201,
            media_type="application/json",
        )

    return router
