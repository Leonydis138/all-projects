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


class ValidationDispatchClaimError(RuntimeError):
    """A worker is not authorized to claim or retrieve this dispatch."""


class ValidationDispatchClaimService:
    """Resolve one opaque queue message for its independently authenticated worker."""

    def __init__(self, *, ledger: Any, control_plane_principal_id: str) -> None:
        if not callable(getattr(ledger, "claim_for_worker", None)):
            raise ValueError("dispatch ledger must provide claim_for_worker")
        try:
            principal = str(UUID(control_plane_principal_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError("control_plane_principal_id must be a canonical UUID") from exc
        if principal != control_plane_principal_id:
            raise ValueError("control_plane_principal_id must be a canonical UUID")
        self.ledger = ledger
        self.control_plane_principal_id = principal

    @staticmethod
    def _authenticated_worker(value: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value):
            raise ValidationDispatchClaimError("authenticated workload identity is invalid")
        return value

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
