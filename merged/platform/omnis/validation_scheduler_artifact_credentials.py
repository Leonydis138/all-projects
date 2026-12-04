"""Short-lived scheduler-only credentials for uploading prepared validation artifacts.

These credentials are intentionally distinct from worker claim, result, and
artifact-download credentials. The artifact service must still authorize the
prepared attempt and assigned worker against its authoritative dispatch ledger.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping
from uuid import UUID, uuid4

from .validation_protocol import (
    ValidationProtocolError,
    canonical_json,
    sign_document,
    verify_document,
)

SCHEDULER_ARTIFACT_UPLOAD_PURPOSE = "omnis-validation-scheduler-artifact-upload"
SCHEDULER_ARTIFACT_UPLOAD_AUDIENCE = "omnis-validation-artifact-upload"
_CREDENTIAL_SCHEMA = "omnis-validation-scheduler-upload-credential-v1"
_MAX_LIFETIME_SECONDS = 300
_CLOCK_SKEW_SECONDS = 30
_IDENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


class SchedulerArtifactCredentialError(ValueError):
    """A scheduler upload credential is malformed, expired, or untrusted."""


@dataclass(frozen=True, slots=True)
class SchedulerArtifactUploadClaims:
    scheduler_id: str
    worker_id: str
    attempt_id: str
    token_id: str
    issued_at: datetime
    expires_at: datetime


def _timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise SchedulerArtifactCredentialError(f"{field} is malformed")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SchedulerArtifactCredentialError(f"{field} is malformed") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise SchedulerArtifactCredentialError(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _canonical_uuid(value: Any, field: str) -> str:
    try:
        normalized = str(UUID(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise SchedulerArtifactCredentialError(f"{field} must be a canonical UUID") from exc
    if normalized != value:
        raise SchedulerArtifactCredentialError(f"{field} must be a canonical UUID")
    return normalized


def issue_scheduler_artifact_upload_credential(
    *,
    scheduler_id: str,
    worker_id: str,
    attempt_id: str,
    private_key: Any,
    lifetime_seconds: int = 120,
    now: datetime | None = None,
) -> str:
    """Issue a bearer credential scoped to one prepared attempt and worker."""
    if not isinstance(scheduler_id, str) or not _IDENTITY.fullmatch(scheduler_id):
        raise SchedulerArtifactCredentialError("scheduler_id is invalid")
    if not isinstance(worker_id, str) or not _IDENTITY.fullmatch(worker_id):
        raise SchedulerArtifactCredentialError("worker_id is invalid")
    attempt = _canonical_uuid(attempt_id, "attempt_id")
    if (
        isinstance(lifetime_seconds, bool)
        or not isinstance(lifetime_seconds, int)
        or not 1 <= lifetime_seconds <= _MAX_LIFETIME_SECONDS
    ):
        raise SchedulerArtifactCredentialError("credential lifetime must be between 1 and 300 seconds")
    issued = now or datetime.now(timezone.utc)
    if issued.tzinfo is None or issued.utcoffset() is None:
        raise SchedulerArtifactCredentialError("credential issue time must be timezone-aware")
    issued = issued.astimezone(timezone.utc)
    payload = {
        "schema": _CREDENTIAL_SCHEMA,
        "scheduler_id": scheduler_id,
        "worker_id": worker_id,
        "attempt_id": attempt,
        "audience": SCHEDULER_ARTIFACT_UPLOAD_AUDIENCE,
        "token_id": str(uuid4()),
        "issued_at": issued.isoformat(),
        "expires_at": (issued + timedelta(seconds=lifetime_seconds)).isoformat(),
    }
    try:
        document = sign_document(
            payload, private_key, purpose=SCHEDULER_ARTIFACT_UPLOAD_PURPOSE
        )
        return base64.urlsafe_b64encode(canonical_json(document)).decode("ascii").rstrip("=")
    except ValidationProtocolError as exc:
        raise SchedulerArtifactCredentialError(
            "unable to issue scheduler artifact credential"
        ) from exc


class SchedulerArtifactUploadCredentialVerifier:
    """Verify scheduler credentials against a separately provisioned key registry."""

    def __init__(
        self,
        *,
        trusted_public_keys: Mapping[str, bytes],
        trusted_scheduler_ids: Mapping[str, str],
        clock_skew_seconds: int = _CLOCK_SKEW_SECONDS,
        max_lifetime_seconds: int = _MAX_LIFETIME_SECONDS,
    ) -> None:
        if not isinstance(trusted_public_keys, Mapping) or not trusted_public_keys:
            raise ValueError("trusted scheduler public keys are required")
        if not isinstance(trusted_scheduler_ids, Mapping) or not trusted_scheduler_ids:
            raise ValueError("trusted key-id-to-scheduler mapping is required")
        if (
            isinstance(clock_skew_seconds, bool)
            or not isinstance(clock_skew_seconds, int)
            or not 0 <= clock_skew_seconds <= 120
        ):
            raise ValueError("clock skew allowance is outside policy")
        if (
            isinstance(max_lifetime_seconds, bool)
            or not isinstance(max_lifetime_seconds, int)
            or not 1 <= max_lifetime_seconds <= _MAX_LIFETIME_SECONDS
        ):
            raise ValueError("maximum credential lifetime is outside policy")
        self.trusted_public_keys = dict(trusted_public_keys)
        self.trusted_scheduler_ids = dict(trusted_scheduler_ids)
        self.clock_skew_seconds = clock_skew_seconds
        self.max_lifetime_seconds = max_lifetime_seconds

    def verify(
        self,
        token: str,
        *,
        expected_attempt_id: str,
        expected_worker_id: str,
        now: datetime | None = None,
    ) -> SchedulerArtifactUploadClaims:
        if (
            not isinstance(token, str)
            or not 1 <= len(token) <= 8192
            or not re.fullmatch(r"[A-Za-z0-9_-]+", token)
        ):
            raise SchedulerArtifactCredentialError("bearer credential is malformed")
        try:
            raw = base64.b64decode(
                token + "=" * (-len(token) % 4), altchars=b"-_", validate=True
            )
            if base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != token:
                raise SchedulerArtifactCredentialError("bearer credential encoding is not canonical")
            document = json.loads(raw.decode("utf-8"))
            if canonical_json(document) != raw:
                raise SchedulerArtifactCredentialError("bearer credential is not canonical")
            payload = verify_document(
                document,
                self.trusted_public_keys,
                expected_purpose=SCHEDULER_ARTIFACT_UPLOAD_PURPOSE,
            )
        except (
            ValueError, UnicodeError, binascii.Error, ValidationProtocolError
        ) as exc:
            raise SchedulerArtifactCredentialError(
                "bearer credential signature or encoding is invalid"
            ) from exc

        required = {
            "schema", "scheduler_id", "worker_id", "attempt_id",
            "audience", "token_id", "issued_at", "expires_at",
        }
        if not isinstance(payload, dict) or set(payload) != required:
            raise SchedulerArtifactCredentialError(
                "credential claims are incomplete or contain unsupported fields"
            )
        if (
            payload["schema"] != _CREDENTIAL_SCHEMA
            or payload["audience"] != SCHEDULER_ARTIFACT_UPLOAD_AUDIENCE
        ):
            raise SchedulerArtifactCredentialError("credential schema or audience is not accepted")
        scheduler_id = payload["scheduler_id"]
        worker_id = payload["worker_id"]
        if not isinstance(scheduler_id, str) or not _IDENTITY.fullmatch(scheduler_id):
            raise SchedulerArtifactCredentialError("scheduler identity is malformed")
        if not isinstance(worker_id, str) or not _IDENTITY.fullmatch(worker_id):
            raise SchedulerArtifactCredentialError("worker identity is malformed")
        attempt = _canonical_uuid(payload["attempt_id"], "attempt_id")
        expected_attempt = _canonical_uuid(expected_attempt_id, "expected_attempt_id")
        if attempt != expected_attempt:
            raise SchedulerArtifactCredentialError("credential is not bound to this attempt")
        if worker_id != expected_worker_id:
            raise SchedulerArtifactCredentialError("credential is not bound to this worker")
        token_id = _canonical_uuid(payload["token_id"], "token_id")
        key_id = document.get("key_id")
        if self.trusted_scheduler_ids.get(key_id) != scheduler_id:
            raise SchedulerArtifactCredentialError(
                "credential signing key is not provisioned for this scheduler"
            )
        issued = _timestamp(payload["issued_at"], "issued_at")
        expires = _timestamp(payload["expires_at"], "expires_at")
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None or current.utcoffset() is None:
            raise SchedulerArtifactCredentialError("verification time must be timezone-aware")
        current = current.astimezone(timezone.utc)
        if issued > current + timedelta(seconds=self.clock_skew_seconds):
            raise SchedulerArtifactCredentialError("credential is not yet valid")
        if expires <= current - timedelta(seconds=self.clock_skew_seconds):
            raise SchedulerArtifactCredentialError("credential has expired")
        if (
            expires <= issued
            or (expires - issued).total_seconds() > self.max_lifetime_seconds
        ):
            raise SchedulerArtifactCredentialError("credential lifetime exceeds policy")
        return SchedulerArtifactUploadClaims(
            scheduler_id=scheduler_id,
            worker_id=worker_id,
            attempt_id=attempt,
            token_id=token_id,
            issued_at=issued,
            expires_at=expires,
        )
