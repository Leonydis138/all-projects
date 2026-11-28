"""Fail-closed publisher for opaque OMNIS validation dispatch messages.

The broker adapter is injected so provider-specific credentials and SDKs remain
outside the platform core. This module never sends source, patches, manifests,
commands, or credentials to the queue.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Mapping, Protocol
from uuid import UUID


MESSAGE_SCHEMA = "omnis-validation-dispatch-v1"
_WORKER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


class ValidationQueue(Protocol):
    """Minimal durable broker contract; publish must return a stable message ID."""

    def publish(self, message: Mapping[str, str], *, idempotency_key: str) -> str:
        """Durably accept one message or raise if acceptance cannot be confirmed."""
        ...


class ValidationDispatchPublishError(RuntimeError):
    """Publishing failed or its durable outcome could not be confirmed."""

    def __init__(self, message: str, *, attempt_id: str, outcome_uncertain: bool):
        super().__init__(message)
        self.attempt_id = attempt_id
        self.outcome_uncertain = outcome_uncertain


class ValidationDispatchPublisher:
    """Publish a prepared dispatch exactly once, failing closed on ambiguity.

    A successful call performs:
      1. prepared -> publishing (committed before broker I/O)
      2. broker publish with attempt_id as idempotency key
      3. publishing -> published only after a stable broker acknowledgement

    Any broker exception or malformed acknowledgement abandons the attempt.
    If persistence of the acknowledgement fails, the publisher makes one
    best-effort abandonment attempt and never republishes. A still-publishing
    row requires operator reconciliation and a new attempt/nonce.
    """

    def __init__(self, *, ledger: Any, queue: ValidationQueue):
        if not callable(getattr(ledger, "begin_publish", None)):
            raise ValueError("dispatch ledger must provide begin_publish")
        if not callable(getattr(ledger, "mark_published", None)):
            raise ValueError("dispatch ledger must provide mark_published")
        if not callable(getattr(ledger, "abandon", None)):
            raise ValueError("dispatch ledger must provide abandon")
        if not callable(getattr(queue, "publish", None)):
            raise ValueError("queue adapter must provide publish")
        self.ledger = ledger
        self.queue = queue

    @staticmethod
    def _uuid(value: Any, field: str) -> str:
        if not isinstance(value, str):
            raise ValueError(f"{field} must be a canonical UUID")
        try:
            normalized = str(UUID(value))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f"{field} must be a canonical UUID") from exc
        if normalized != value:
            raise ValueError(f"{field} must be a canonical UUID")
        return normalized

    @staticmethod
    def _required_text(value: Any, field: str, max_length: int = 256) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > max_length:
            raise ValueError(f"{field} must be a non-empty bounded string")
        return value.strip()

    @classmethod
    def _message(cls, dispatch: Mapping[str, Any]) -> dict[str, str]:
        if not isinstance(dispatch, Mapping):
            raise ValueError("prepared dispatch record is required")
        if dispatch.get("state") != "prepared":
            raise ValueError("only a prepared dispatch can be published")
        tenant_id = cls._uuid(dispatch.get("tenant_id"), "tenant_id")
        job_id = cls._uuid(dispatch.get("job_id"), "job_id")
        attempt_id = cls._uuid(dispatch.get("attempt_id"), "attempt_id")
        worker_id = cls._required_text(dispatch.get("worker_id"), "worker_id", 128)
        if not _WORKER_ID.fullmatch(worker_id):
            raise ValueError("worker_id is invalid")
        manifest_sha256 = dispatch.get("manifest_sha256")
        if not isinstance(manifest_sha256, str) or not _SHA256.fullmatch(manifest_sha256):
            raise ValueError("manifest_sha256 must be lowercase SHA-256 hex")
        return parse_validation_dispatch_message({
            "schema": MESSAGE_SCHEMA,
            "tenant_id": tenant_id,
            "job_id": job_id,
            "attempt_id": attempt_id,
            "worker_id": worker_id,
            "manifest_sha256": manifest_sha256,
        }).to_dict()

    def publish_prepared(
        self, *, tenant_id: str, principal_id: str, dispatch: Mapping[str, Any]
    ) -> dict[str, str]:
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        message = self._message(dispatch)
        if message["tenant_id"] != tenant:
            raise ValueError("dispatch tenant does not match scheduler scope")
        attempt_id = message["attempt_id"]

        # This durable transition must commit before the external side effect.
        publishing = self.ledger.begin_publish(
            tenant_id=tenant, principal_id=principal, attempt_id=attempt_id
        )
        # Never trust caller-supplied queue metadata after changing ledger state.
        # Compare it with the row returned by the tenant-scoped UPDATE ... RETURNING.
        persisted_matches = (
            isinstance(publishing, Mapping)
            and publishing.get("state") == "publishing"
            and publishing.get("tenant_id") == tenant
            and str(publishing.get("job_id")) == message["job_id"]
            and publishing.get("worker_id") == message["worker_id"]
            and str(publishing.get("manifest_sha256", "")).strip() == message["manifest_sha256"]
            and str(publishing.get("attempt_id")) == attempt_id
        )
        if not persisted_matches:
            try:
                self.ledger.abandon(
                    tenant_id=tenant,
                    principal_id=principal,
                    attempt_id=attempt_id,
                    failure_code="persisted_dispatch_metadata_mismatch",
                )
            except Exception as exc:
                raise ValidationDispatchPublishError(
                    "persisted dispatch metadata did not match the requested message and "
                    "abandonment failed; no queue publish was attempted",
                    attempt_id=attempt_id,
                    outcome_uncertain=False,
                ) from exc
            raise ValidationDispatchPublishError(
                "persisted dispatch metadata did not match the requested message; "
                "attempt was abandoned without publishing",
                attempt_id=attempt_id,
                outcome_uncertain=False,
            )

        try:
            broker_message_id = self.queue.publish(
                message, idempotency_key=attempt_id
            )
            broker_message_id = self._required_text(
                broker_message_id, "broker_message_id", 200
            )
        except Exception as exc:
            try:
                self.ledger.abandon(
                    tenant_id=tenant,
                    principal_id=principal,
                    attempt_id=attempt_id,
                    failure_code="broker_publish_outcome_unknown",
                )
            except Exception as abandon_exc:
                raise ValidationDispatchPublishError(
                    "broker outcome is unknown and dispatch abandonment could not be persisted; "
                    "do not retry this attempt; operator reconciliation required",
                    attempt_id=attempt_id,
                    outcome_uncertain=True,
                ) from abandon_exc
            raise ValidationDispatchPublishError(
                "broker outcome is unknown; dispatch was abandoned and must not be retried",
                attempt_id=attempt_id,
                outcome_uncertain=True,
            ) from exc

        try:
            self.ledger.mark_published(
                tenant_id=tenant,
                principal_id=principal,
                attempt_id=attempt_id,
                broker_message_id=broker_message_id,
            )
        except Exception as exc:
            try:
                self.ledger.abandon(
                    tenant_id=tenant,
                    principal_id=principal,
                    attempt_id=attempt_id,
                    failure_code="broker_ack_persist_failed",
                )
            except Exception:
                pass
            raise ValidationDispatchPublishError(
                "broker acknowledged the message but acknowledgement persistence failed; "
                "do not republish this attempt",
                attempt_id=attempt_id,
                outcome_uncertain=True,
            ) from exc

        return {
            **message,
            "broker_message_id": broker_message_id,
            "state": "published",
        }



@dataclass(frozen=True, slots=True)
class ValidationDispatchMessage:
    """Validated, immutable queue envelope; contains no executable input."""

    schema: str
    tenant_id: str
    job_id: str
    attempt_id: str
    worker_id: str
    manifest_sha256: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def parse_validation_dispatch_message(value: Any) -> ValidationDispatchMessage:
    """Parse the exact allowlisted queue schema and reject unknown fields."""
    if not isinstance(value, Mapping):
        raise ValueError("dispatch queue message must be an object")
    expected = {
        "schema", "tenant_id", "job_id", "attempt_id",
        "worker_id", "manifest_sha256",
    }
    if set(value.keys()) != expected:
        raise ValueError("dispatch queue message has missing or unsupported fields")
    if value.get("schema") != MESSAGE_SCHEMA:
        raise ValueError("dispatch queue message schema is unsupported")
    tenant_id = ValidationDispatchPublisher._uuid(value.get("tenant_id"), "tenant_id")
    job_id = ValidationDispatchPublisher._uuid(value.get("job_id"), "job_id")
    attempt_id = ValidationDispatchPublisher._uuid(value.get("attempt_id"), "attempt_id")
    worker_id = ValidationDispatchPublisher._required_text(value.get("worker_id"), "worker_id", 128)
    if not _WORKER_ID.fullmatch(worker_id):
        raise ValueError("worker_id is invalid")
    manifest_sha256 = value.get("manifest_sha256")
    if not isinstance(manifest_sha256, str) or not _SHA256.fullmatch(manifest_sha256):
        raise ValueError("manifest_sha256 must be lowercase SHA-256 hex")
    return ValidationDispatchMessage(
        schema=MESSAGE_SCHEMA,
        tenant_id=tenant_id,
        job_id=job_id,
        attempt_id=attempt_id,
        worker_id=worker_id,
        manifest_sha256=manifest_sha256,
    )
