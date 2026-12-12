"""Short-lived Ed25519 workload credentials and claim endpoint.

Credentials are bearer tokens intended for TLS-protected control-plane transport.
The trusted keyring and key-id-to-worker mapping are provisioned out of band.
No worker identity is accepted from the queue message or request body.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Protocol
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from .validation_dispatch_claim import (
    ValidationDispatchClaimError,
    ValidationDispatchClaimService,
)
from .validation_protocol import (
    ValidationProtocolError,
    canonical_json,
    sign_document,
    verify_document,
)

WORKER_CREDENTIAL_PURPOSE = "omnis-validation-worker-credential"
WORKER_CREDENTIAL_AUDIENCE = "omnis-validation-dispatch-claim"
WORKER_RESULT_CREDENTIAL_AUDIENCE = "omnis-validation-result-submit"
WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE = "omnis-validation-artifact-transfer"
_WORKER_CREDENTIAL_AUDIENCES = {
    WORKER_CREDENTIAL_AUDIENCE,
    WORKER_RESULT_CREDENTIAL_AUDIENCE,
    WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
}
_MAX_CREDENTIAL_LIFETIME_SECONDS = 300
_MAX_CLAIM_BODY_BYTES = 4096
_CLOCK_SKEW_SECONDS = 30
_WORKER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


def _unique_json_object(pairs):
    """Reject ambiguous JSON objects instead of silently keeping the last key."""
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON object key")
        value[key] = item
    return value


class WorkerCredentialError(ValueError):
    """A workload credential is invalid, expired, or not trusted."""


class WorkerCredentialReplayGuard(Protocol):
    """Atomically consume a signed credential token identifier until expiry."""

    def consume(self, *, token_id: str, expires_at: datetime) -> bool:
        """Return true exactly once; fail closed on replay or storage failure."""


class PostgresWorkerCredentialReplayGuard:
    """Persist one-use worker credential IDs through a narrow database function."""

    def __init__(self, *, dsn: str | None = None, connect_factory: Any = None) -> None:
        if (dsn is None) == (connect_factory is None):
            raise ValueError("provide exactly one worker credential replay DSN or connection factory")
        if dsn is not None and (not isinstance(dsn, str) or not dsn.strip()):
            raise ValueError("worker credential replay DSN is invalid")
        if connect_factory is not None and not callable(connect_factory):
            raise ValueError("worker credential replay connection factory is invalid")
        self.dsn = dsn
        self.connect_factory = connect_factory

    def _connect(self):
        if self.connect_factory is not None:
            return self.connect_factory()
        try:
            from psycopg.rows import tuple_row
            from .postgres_connection import connect_postgres
            return connect_postgres(self.dsn, tuple_row, statement_timeout_ms=5000)
        except Exception:
            raise RuntimeError("worker credential replay store is unavailable") from None

    def consume(self, *, token_id: str, expires_at: datetime) -> bool:
        try:
            canonical = str(UUID(token_id))
        except (TypeError, ValueError, AttributeError):
            return False
        if canonical != token_id or expires_at.tzinfo is None or expires_at.utcoffset() is None:
            return False
        with self._connect() as db:
            row = db.execute(
                "SELECT omnis.consume_validation_worker_credential(%s, %s)",
                (canonical, expires_at),
            ).fetchone()
        return bool(row and row[0] is True)


def _parse_time(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise WorkerCredentialError(f"{field} is malformed")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise WorkerCredentialError(f"{field} is malformed") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise WorkerCredentialError(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc)


def issue_worker_credential(*, worker_id: str, attempt_id: str, private_key: Any,
                            lifetime_seconds: int = 120,
                            audience: str = WORKER_CREDENTIAL_AUDIENCE,
                            now: datetime | None = None) -> str:
    """Issue a compact signed bearer credential for a provisioned worker."""
    if not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
        raise WorkerCredentialError("worker_id is invalid")
    try:
        canonical_attempt_id = str(UUID(attempt_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise WorkerCredentialError("attempt_id must be a canonical UUID") from exc
    if canonical_attempt_id != attempt_id:
        raise WorkerCredentialError("attempt_id must be a canonical UUID")
    if isinstance(lifetime_seconds, bool) or not isinstance(lifetime_seconds, int) or not 1 <= lifetime_seconds <= _MAX_CREDENTIAL_LIFETIME_SECONDS:
        raise WorkerCredentialError("credential lifetime must be between 1 and 300 seconds")
    if audience not in _WORKER_CREDENTIAL_AUDIENCES:
        raise WorkerCredentialError("credential audience is not supported")
    issued = now or datetime.now(timezone.utc)
    if issued.tzinfo is None or issued.utcoffset() is None:
        raise WorkerCredentialError("credential issue time must be timezone-aware")
    issued = issued.astimezone(timezone.utc)
    payload = {
        "schema": "omnis-validation-worker-credential-v1",
        "worker_id": worker_id,
        "attempt_id": canonical_attempt_id,
        "audience": audience,
        "token_id": str(uuid4()),
        "issued_at": issued.isoformat(),
        "expires_at": (issued + timedelta(seconds=lifetime_seconds)).isoformat(),
    }
    try:
        document = sign_document(payload, private_key, purpose=WORKER_CREDENTIAL_PURPOSE)
        encoded = base64.urlsafe_b64encode(canonical_json(document)).decode("ascii").rstrip("=")
        return encoded
    except ValidationProtocolError as exc:
        raise WorkerCredentialError("unable to issue workload credential") from exc


class WorkerCredentialVerifier:
    """Verify short-lived bearer credentials against an out-of-band worker keyring."""

    def __init__(self, *, trusted_public_keys: Mapping[str, bytes],
                 trusted_worker_ids: Mapping[str, str],
                 audience: str = WORKER_CREDENTIAL_AUDIENCE,
                 clock_skew_seconds: int = _CLOCK_SKEW_SECONDS,
                 max_lifetime_seconds: int = _MAX_CREDENTIAL_LIFETIME_SECONDS,
                 replay_guard: WorkerCredentialReplayGuard | None = None) -> None:
        if not isinstance(trusted_public_keys, Mapping) or not trusted_public_keys:
            raise ValueError("trusted worker public keys are required")
        if not isinstance(trusted_worker_ids, Mapping) or not trusted_worker_ids:
            raise ValueError("trusted key-id-to-worker mapping is required")
        if audience not in _WORKER_CREDENTIAL_AUDIENCES:
            raise ValueError("worker credential audience is fixed by protocol")
        if isinstance(clock_skew_seconds, bool) or not isinstance(clock_skew_seconds, int) or not 0 <= clock_skew_seconds <= 120:
            raise ValueError("clock skew allowance is outside policy")
        if isinstance(max_lifetime_seconds, bool) or not isinstance(max_lifetime_seconds, int) or not 1 <= max_lifetime_seconds <= _MAX_CREDENTIAL_LIFETIME_SECONDS:
            raise ValueError("maximum credential lifetime is outside policy")
        self.trusted_public_keys = dict(trusted_public_keys)
        self.trusted_worker_ids = dict(trusted_worker_ids)
        self.audience = audience
        self.clock_skew_seconds = clock_skew_seconds
        self.max_lifetime_seconds = max_lifetime_seconds
        self.replay_guard = replay_guard

    def verify(self, token: str, *, expected_attempt_id: str, now: datetime | None = None,
               consume: bool = False) -> str:
        if not isinstance(token, str) or not 1 <= len(token) <= 8192 or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
            raise WorkerCredentialError("bearer credential is malformed")
        try:
            raw = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
            canonical_token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
            if canonical_token != token:
                raise WorkerCredentialError("bearer credential encoding is not canonical")
            import json
            document = json.loads(raw.decode("utf-8"))
            if canonical_json(document) != raw:
                raise WorkerCredentialError("bearer credential is not canonical")
            payload = verify_document(document, self.trusted_public_keys,
                                      expected_purpose=WORKER_CREDENTIAL_PURPOSE)
        except (ValueError, UnicodeError, binascii.Error, ValidationProtocolError) as exc:
            raise WorkerCredentialError("bearer credential signature or encoding is invalid") from exc
        if set(payload) != {"schema", "worker_id", "attempt_id", "audience", "token_id", "issued_at", "expires_at"}:
            raise WorkerCredentialError("credential claims are incomplete or contain unsupported fields")
        if payload.get("schema") != "omnis-validation-worker-credential-v1" or payload.get("audience") != self.audience:
            raise WorkerCredentialError("credential schema or audience is not accepted")
        worker_id = payload.get("worker_id")
        if not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
            raise WorkerCredentialError("credential worker identity is malformed")
        try:
            credential_attempt_id = str(UUID(payload.get("attempt_id")))
            expected_attempt = str(UUID(expected_attempt_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise WorkerCredentialError("attempt_id must be a canonical UUID") from exc
        if credential_attempt_id != payload.get("attempt_id") or expected_attempt != expected_attempt_id:
            raise WorkerCredentialError("attempt_id must be canonical")
        if credential_attempt_id != expected_attempt:
            raise WorkerCredentialError("credential is not bound to this attempt")
        try:
            token_id = str(UUID(payload.get("token_id")))
        except (ValueError, TypeError, AttributeError) as exc:
            raise WorkerCredentialError("credential token_id must be a UUID") from exc
        if token_id != payload.get("token_id"):
            raise WorkerCredentialError("credential token_id must be canonical")
        key_id = document.get("key_id") if isinstance(document, dict) else None
        if self.trusted_worker_ids.get(key_id) != worker_id:
            raise WorkerCredentialError("credential signing key is not provisioned for this worker")
        issued = _parse_time(payload.get("issued_at"), "issued_at")
        expires = _parse_time(payload.get("expires_at"), "expires_at")
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None or current.utcoffset() is None:
            raise WorkerCredentialError("verification time must be timezone-aware")
        current = current.astimezone(timezone.utc)
        if issued > current + timedelta(seconds=self.clock_skew_seconds):
            raise WorkerCredentialError("credential is not yet valid")
        if expires <= current - timedelta(seconds=self.clock_skew_seconds):
            raise WorkerCredentialError("credential has expired")
        if expires <= issued or (expires - issued).total_seconds() > self.max_lifetime_seconds:
            raise WorkerCredentialError("credential lifetime exceeds policy")
        if consume:
            if self.replay_guard is None:
                raise WorkerCredentialError("credential replay protection is not configured")
            try:
                accepted = self.replay_guard.consume(token_id=token_id, expires_at=expires)
            except Exception as exc:
                raise WorkerCredentialError("credential replay protection is unavailable") from exc
            if accepted is not True:
                raise WorkerCredentialError("credential has already been consumed")
        return worker_id


def create_worker_claim_router(*, service: ValidationDispatchClaimService,
                               verifier: WorkerCredentialVerifier,
                               require_https: bool = False,
                               route_path: str = "/internal/validation/dispatch/claim") -> APIRouter:
    """Create the authenticated claim endpoint for inclusion by a host API.

    The host MUST serve this route only over HTTPS and provision verifier keys
    out of band. The worker sends the opaque queue envelope as JSON and its
    signed credential as an Authorization bearer token.
    """
    if not isinstance(service, ValidationDispatchClaimService):
        raise ValueError("a configured validation dispatch claim service is required")
    if not isinstance(verifier, WorkerCredentialVerifier):
        raise ValueError("a configured worker credential verifier is required")
    if verifier.replay_guard is None:
        raise ValueError("a durable worker credential replay guard is required")
    router = APIRouter()

    if not isinstance(require_https, bool):
        raise ValueError("require_https must be boolean")
    if route_path not in {"/internal/validation/dispatch/claim", "/internal/validation/circleci/dispatch/claim"}:
        raise ValueError("worker claim route path is not allowlisted")

    @router.post(route_path)
    async def claim_dispatch(request: Request):
        if require_https and request.url.scheme != "https":
            raise HTTPException(status_code=400, detail="https_required")
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPException(status_code=415, detail="application_json_required")
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > _MAX_CLAIM_BODY_BYTES:
                    raise HTTPException(status_code=413, detail="dispatch_envelope_too_large")
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="content_length_invalid") from exc
        try:
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > _MAX_CLAIM_BODY_BYTES:
                    raise HTTPException(status_code=413, detail="dispatch_envelope_too_large")
            envelope = json.loads(body, object_pairs_hook=_unique_json_object)
            if not isinstance(envelope, dict):
                raise ValueError("dispatch envelope must be an object")
        except HTTPException:
            raise
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail="dispatch_envelope_invalid") from exc

        authorization = request.headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token or " " in token.strip():
            raise HTTPException(status_code=401, detail="worker_credential_required")
        attempt_only = set(envelope) == {"attempt_id"}
        try:
            worker_id = verifier.verify(
                token.strip(), expected_attempt_id=envelope.get("attempt_id"), consume=True
            )
        except WorkerCredentialError as exc:
            raise HTTPException(status_code=401, detail="worker_credential_invalid") from exc

        try:
            if attempt_only:
                result = await run_in_threadpool(
                    service.claim_by_attempt,
                    attempt_id=envelope.get("attempt_id"),
                    authenticated_worker_id=worker_id,
                )
            else:
                result = await run_in_threadpool(
                    service.claim,
                    queue_message=envelope,
                    authenticated_worker_id=worker_id,
                )
            return result
        except ValidationDispatchClaimError as exc:
            if "does not match" in str(exc):
                raise HTTPException(status_code=403, detail="worker_dispatch_mismatch") from exc
            raise HTTPException(status_code=409, detail="dispatch_unavailable") from exc

    return router
