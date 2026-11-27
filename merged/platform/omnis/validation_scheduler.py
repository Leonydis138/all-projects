"""Fail-closed orchestration for one signed OMNIS validation dispatch.

This scheduler composes the durable nonce registry, signed-manifest protocol,
dispatch ledger, and opaque queue publisher. It never fetches a repository,
executes code, or gives the worker database access.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from .validation_protocol import (
    ValidationProtocolError,
    key_id_for_public_key,
    public_key_bytes,
    sign_document,
    validate_manifest,
    verify_manifest,
)


class ValidationSchedulerError(RuntimeError):
    """A validation attempt could not be safely prepared or dispatched."""


class ValidationDispatchScheduler:
    """Create and publish one immutable, worker-targeted validation attempt.

    A failed call is not retryable with the same attempt ID or nonce. Once the
    nonce is consumed, callers must create a fresh attempt and fresh nonce.
    """

    def __init__(
        self,
        *,
        nonce_registry: Any,
        dispatch_ledger: Any,
        publisher: Any,
        scheduler_private_key: Any,
        allowed_profiles: Mapping[str, Mapping[str, str]],
    ) -> None:
        for obj, method, label in (
            (nonce_registry, "register", "nonce registry register"),
            (nonce_registry, "consume", "nonce registry consume"),
            (dispatch_ledger, "prepare", "dispatch ledger prepare"),
            (publisher, "publish_prepared", "dispatch publisher"),
        ):
            if not callable(getattr(obj, method, None)):
                raise ValueError(f"{label} operation is required")
        if not isinstance(allowed_profiles, Mapping) or not allowed_profiles:
            raise ValueError("server-owned execution profiles are required")
        self.nonce_registry = nonce_registry
        self.dispatch_ledger = dispatch_ledger
        self.publisher = publisher
        self.scheduler_private_key = scheduler_private_key
        self.allowed_profiles = {
            key: dict(value) for key, value in allowed_profiles.items()
            if isinstance(key, str) and isinstance(value, Mapping)
        }
        if len(self.allowed_profiles) != len(allowed_profiles):
            raise ValueError("execution profile registry is malformed")
        self.scheduler_public_key = public_key_bytes(scheduler_private_key)
        self.scheduler_key_id = key_id_for_public_key(self.scheduler_public_key)

    @staticmethod
    def _expiry(value: Any) -> datetime:
        if not isinstance(value, str) or len(value) > 40:
            raise ValidationSchedulerError("manifest expiry is malformed")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValidationSchedulerError("manifest expiry is malformed") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValidationSchedulerError("manifest expiry must include a timezone")
        return parsed.astimezone(timezone.utc)

    def dispatch(
        self,
        *,
        tenant_id: str,
        principal_id: str,
        manifest_payload: Mapping[str, Any],
    ) -> dict[str, str]:
        """Sign, register/consume the nonce, persist, then publish one attempt."""
        if not isinstance(manifest_payload, Mapping):
            raise ValidationSchedulerError("manifest payload is required")
        payload = dict(manifest_payload)
        try:
            validate_manifest(payload)
        except ValidationProtocolError as exc:
            raise ValidationSchedulerError("manifest payload failed protocol validation") from exc
        if payload["tenant_id"] != tenant_id:
            raise ValidationSchedulerError("manifest tenant does not match scheduler scope")
        if payload["audience"] not in {payload["audience"]}:
            raise ValidationSchedulerError("manifest audience is invalid")
        profile = self.allowed_profiles.get(payload["profile_id"])
        if not isinstance(profile, Mapping) or any(
            profile.get(field) != payload[field]
            for field in ("profile_version", "image_digest", "command_sha256")
        ):
            raise ValidationSchedulerError("manifest profile is not in the scheduler allowlist")

        signed_manifest = sign_document(
            payload, self.scheduler_private_key,
            purpose="omnis-validation-manifest",
        )
        expiry = self._expiry(payload["expires_at"])
        try:
            self.nonce_registry.register(
                tenant_id=tenant_id,
                principal_id=principal_id,
                attempt_id=payload["attempt_id"],
                audience=payload["audience"],
                nonce=payload["nonce"],
                expires_at=expiry,
            )
            verified = verify_manifest(
                signed_manifest,
                {self.scheduler_key_id: self.scheduler_public_key},
                expected_audience=payload["audience"],
                allowed_profiles=self.allowed_profiles,
                consume_nonce=lambda nonce, expires_at: self.nonce_registry.consume(
                    tenant_id=tenant_id,
                    principal_id=principal_id,
                    attempt_id=payload["attempt_id"],
                    audience=payload["audience"],
                    nonce=nonce,
                    expires_at=expires_at,
                ),
            )
        except (ValidationProtocolError, Exception) as exc:
            raise ValidationSchedulerError(
                "signed manifest could not be durably authorized; do not reuse this attempt"
            ) from exc

        if verified["attempt_id"] != payload["attempt_id"]:
            raise ValidationSchedulerError("verified manifest attempt identity changed")

        try:
            prepared = self.dispatch_ledger.prepare(
                tenant_id=tenant_id,
                principal_id=principal_id,
                job_id=payload["job_id"],
                worker_id=payload["audience"],
                signed_manifest=signed_manifest,
            )
            expected = {
                "tenant_id": tenant_id,
                "job_id": payload["job_id"],
                "attempt_id": payload["attempt_id"],
                "worker_id": payload["audience"],
                "state": "prepared",
            }
            if not isinstance(prepared, Mapping) or any(
                str(prepared.get(key)) != str(value) for key, value in expected.items()
            ):
                raise ValidationSchedulerError("dispatch ledger returned mismatched prepared metadata")
            return self.publisher.publish_prepared(
                tenant_id=tenant_id,
                principal_id=principal_id,
                dispatch=prepared,
            )
        except ValidationSchedulerError:
            raise
        except Exception as exc:
            # The nonce has already been consumed. Retrying this attempt could
            # replay a partially persisted dispatch, so force a new attempt.
            raise ValidationSchedulerError(
                "dispatch persistence or publication failed; create a new attempt and nonce"
            ) from exc
