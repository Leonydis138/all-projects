"""Authenticated, bounded transport for signed validation worker results.

The worker credential has a distinct audience from dispatch claiming. The
collector remains the authority for all signature, manifest, dispatch and
immutable persistence checks.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from .postgres_validation_evidence import (
    PostgresValidationEvidenceCollector,
    ValidationEvidenceError,
)
from .postgres_audit import PostgresAuditLog
from .validation_worker_credentials import (
    WORKER_RESULT_CREDENTIAL_AUDIENCE,
    WorkerCredentialError,
    WorkerCredentialVerifier,
)

_MAX_RESULT_BODY_BYTES = 524_288


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def create_worker_result_router(
    *,
    collector: PostgresValidationEvidenceCollector,
    audit_log: PostgresAuditLog,
    verifier: WorkerCredentialVerifier,
    require_https: bool = True,
) -> APIRouter:
    """Create a worker result endpoint; never trusts request identity fields."""
    if not isinstance(collector, PostgresValidationEvidenceCollector):
        raise ValueError("a configured PostgreSQL validation evidence collector is required")
    if not isinstance(audit_log, PostgresAuditLog):
        raise ValueError("a PostgreSQL audit log sharing the collector transaction is required")
    if not isinstance(verifier, WorkerCredentialVerifier):
        raise ValueError("a configured worker result credential verifier is required")
    if verifier.replay_guard is None:
        raise ValueError("a durable worker result credential replay guard is required")
    if not isinstance(require_https, bool):
        raise ValueError("require_https must be boolean")
    if verifier.audience != WORKER_RESULT_CREDENTIAL_AUDIENCE:
        raise ValueError("worker result verifier must use the result-submit audience")

    router = APIRouter()

    @router.post("/internal/validation/results")
    async def submit_validation_result(request: Request):
        if require_https and request.url.scheme != "https":
            raise HTTPException(status_code=400, detail="https_required")
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPException(status_code=415, detail="application_json_required")
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > _MAX_RESULT_BODY_BYTES:
                    raise HTTPException(status_code=413, detail="validation_result_too_large")
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="content_length_invalid") from exc

        try:
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > _MAX_RESULT_BODY_BYTES:
                    raise HTTPException(status_code=413, detail="validation_result_too_large")
            envelope = json.loads(bytes(body), object_pairs_hook=_reject_duplicate_keys)
            if not isinstance(envelope, dict) or set(envelope) != {
                "schema", "tenant_id", "job_id", "manifest_document", "result_document"
            }:
                raise ValueError("result envelope fields are invalid")
            if envelope["schema"] != "omnis-validation-result-submission-v1":
                raise ValueError("result envelope schema is unsupported")
            if not isinstance(envelope["manifest_document"], dict) or not isinstance(envelope["result_document"], dict):
                raise ValueError("signed documents must be objects")
            result_payload = envelope["result_document"].get("payload")
            if not isinstance(result_payload, dict):
                raise ValueError("signed result payload is invalid")
        except HTTPException:
            raise
        except (ValueError, TypeError, UnicodeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail="validation_result_envelope_invalid") from exc

        authorization = request.headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token or " " in token.strip():
            raise HTTPException(status_code=401, detail="worker_credential_required")
        try:
            worker_id = verifier.verify(
                token.strip(), expected_attempt_id=result_payload.get("attempt_id"), consume=True
            )
        except WorkerCredentialError as exc:
            raise HTTPException(status_code=401, detail="worker_credential_invalid") from exc
        if result_payload.get("worker_id") != worker_id:
            raise HTTPException(status_code=403, detail="worker_result_identity_mismatch")

        try:
            # Signature verification, dispatch binding, evidence insert, audit
            # append and terminal transition are one collector-owned transaction.
            saved = await run_in_threadpool(
                collector.record_verified_result,
                manifest_document=envelope["manifest_document"],
                result_document=envelope["result_document"],
                tenant_id=envelope["tenant_id"],
                job_id=envelope["job_id"],
                audit_log=audit_log,
            )
            return saved
        except ValidationEvidenceError as exc:
            message = str(exc)
            if "not collectable" in message or "no durable dispatch" in message:
                raise HTTPException(status_code=409, detail="validation_attempt_unavailable") from exc
            if "does not match" in message or "identity" in message:
                raise HTTPException(status_code=403, detail="validation_result_binding_mismatch") from exc
            raise HTTPException(status_code=422, detail="validation_result_rejected") from exc

    return router
