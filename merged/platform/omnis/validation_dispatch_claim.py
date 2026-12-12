"""Authenticated control-plane claim for opaque validation dispatch messages.

This is a provider-neutral service boundary, not an HTTP or mTLS implementation.
The transport adapter must authenticate the workload and pass the worker identity
derived from that verified credential as authenticated_worker_id.
"""
from __future__ import annotations

import re
from typing import Any, Mapping
from uuid import UUID

from .validation_dispatch_publisher import parse_validation_dispatch_message
from .validation_protocol import canonical_json, sha256_hex


class ValidationDispatchClaimError(RuntimeError):
    """A worker is not authorized to claim or retrieve this dispatch."""


class ValidationDispatchClaimService:
    """Resolve one opaque queue message for its independently authenticated worker."""

    def __init__(
        self, *, ledger: Any, control_plane_principal_id: str | None = None
    ) -> None:
        has_queue_claim = callable(getattr(ledger, "claim_for_worker", None))
        has_attempt_claim = callable(getattr(ledger, "claim_for_worker_by_attempt", None))
        if not has_queue_claim and not has_attempt_claim:
            raise ValueError("dispatch ledger must provide a supported worker claim capability")
        if has_queue_claim:
            if not isinstance(control_plane_principal_id, str):
                raise ValueError("control_plane_principal_id is required for queue claims")
            try:
                principal = str(UUID(control_plane_principal_id))
            except (TypeError, ValueError, AttributeError) as exc:
                raise ValueError("control_plane_principal_id must be a canonical UUID") from exc
            if principal != control_plane_principal_id:
                raise ValueError("control_plane_principal_id must be a canonical UUID")
        else:
            principal = None
        self.ledger = ledger
        self.control_plane_principal_id = principal

    @staticmethod
    def _authenticated_worker(value: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value):
            raise ValidationDispatchClaimError("authenticated workload identity is invalid")
        return value

    def claim_by_attempt(
        self, *, attempt_id: str, authenticated_worker_id: str
    ) -> dict[str, Any]:
        """Claim a CircleCI attempt using only the OIDC-bound attempt UUID.

        The worker identity must come from the verified short-lived credential.
        The database capability resolves tenant/job/manifest fields by the
        attempt UUID and worker ID, and atomically moves exactly one published
        row to running. No caller-supplied tenant, job, or digest is accepted.
        """
        if not callable(getattr(self.ledger, "claim_for_worker_by_attempt", None)):
            raise ValidationDispatchClaimError("attempt-only claim capability is unavailable")
        try:
            attempt = str(UUID(attempt_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValidationDispatchClaimError("attempt_id must be a canonical UUID") from exc
        if attempt != attempt_id:
            raise ValidationDispatchClaimError("attempt_id must be a canonical UUID")
        worker = self._authenticated_worker(authenticated_worker_id)
        try:
            claimed = self.ledger.claim_for_worker_by_attempt(
                attempt_id=attempt, worker_id=worker
            )
            if not isinstance(claimed, Mapping) or claimed.get("state") != "running":
                raise ValidationDispatchClaimError("dispatch claim was not confirmed")
            manifest = claimed.get("signed_manifest")
            if not isinstance(manifest, Mapping) or not isinstance(manifest.get("payload"), Mapping):
                raise ValidationDispatchClaimError("claimed signed manifest is unavailable")
            payload = manifest["payload"]
            digest = sha256_hex(canonical_json(manifest))
            if (
                str(claimed.get("attempt_id")) != attempt
                or claimed.get("worker_id") != worker
                or digest != str(claimed.get("manifest_sha256", "")).strip()
                or payload.get("attempt_id") != attempt
                or payload.get("tenant_id") != str(claimed.get("tenant_id"))
                or payload.get("job_id") != str(claimed.get("job_id"))
                or payload.get("audience") != worker
            ):
                raise ValidationDispatchClaimError("claimed manifest identity or digest is inconsistent")
            return {
                "tenant_id": str(claimed["tenant_id"]),
                "job_id": str(claimed["job_id"]),
                "attempt_id": attempt,
                "worker_id": worker,
                "manifest_sha256": digest,
                "signed_manifest": dict(manifest),
            }
        except ValidationDispatchClaimError:
            raise
        except Exception as exc:
            raise ValidationDispatchClaimError("dispatch claim could not be completed") from exc

    def claim(self, *, queue_message: Mapping[str, Any],
              authenticated_worker_id: str) -> dict[str, Any]:
        """Return the signed manifest only after an atomic worker-bound claim.

        authenticated_worker_id must come from the transport's verified
        workload credential, never from queue_message or a caller-controlled
        HTTP header/body field.
        """
        try:
            message = parse_validation_dispatch_message(queue_message)
            worker = self._authenticated_worker(authenticated_worker_id)
            if worker != message.worker_id:
                raise ValidationDispatchClaimError(
                    "authenticated worker does not match dispatch audience"
                )
            claimed = self.ledger.claim_for_worker(
                tenant_id=message.tenant_id,
                principal_id=self.control_plane_principal_id,
                worker_id=worker,
                job_id=message.job_id,
                attempt_id=message.attempt_id,
                manifest_sha256=message.manifest_sha256,
            )
            if not isinstance(claimed, Mapping) or claimed.get("state") != "running":
                raise ValidationDispatchClaimError("dispatch claim was not confirmed")
            manifest = claimed.get("signed_manifest")
            if not isinstance(manifest, Mapping):
                raise ValidationDispatchClaimError("claimed signed manifest is unavailable")
            return {
                "tenant_id": message.tenant_id,
                "job_id": message.job_id,
                "attempt_id": message.attempt_id,
                "worker_id": worker,
                "manifest_sha256": message.manifest_sha256,
                "signed_manifest": dict(manifest),
            }
        except ValidationDispatchClaimError:
            raise
        except Exception as exc:
            # Avoid leaking tenant/dispatch existence or database details to workers.
            raise ValidationDispatchClaimError("dispatch claim could not be completed") from exc
