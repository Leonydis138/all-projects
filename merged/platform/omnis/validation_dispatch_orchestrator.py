"""Trusted scheduler orchestration from signed manifest to durable queue.

This service accepts only operator-owned issuer/ledger/publisher dependencies.
It is intentionally not an HTTP endpoint: current proposal state and immutable
repository intake must be validated by the host control plane before dispatch.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID


class ValidationDispatchOrchestrationError(RuntimeError):
    """A signed dispatch could not be durably prepared and published."""


class ValidationDispatchOrchestrator:
    """Issue, persist, then publish a single-use validation attempt in order."""

    def __init__(self, *, issuer: Any, ledger: Any, publisher: Any) -> None:
        if not callable(getattr(issuer, "issue", None)):
            raise ValueError("signed validation dispatch issuer is required")
        if not callable(getattr(ledger, "prepare", None)):
            raise ValueError("durable validation dispatch ledger is required")
        if not callable(getattr(publisher, "publish_prepared", None)):
            raise ValueError("durable validation dispatch publisher is required")
        if getattr(publisher, "ledger", None) is not ledger:
            raise ValueError("publisher and orchestrator must share the same dispatch ledger")
        self.issuer = issuer
        self.ledger = ledger
        self.publisher = publisher

    @staticmethod
    def _uuid(value: str, field: str) -> str:
        if not isinstance(value, str):
            raise ValueError(f"{field} must be a canonical UUID")
        try:
            normalized = str(UUID(value))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError(f"{field} must be a canonical UUID") from exc
        if normalized != value:
            raise ValueError(f"{field} must be a canonical UUID")
        return normalized

    def dispatch(
        self,
        *,
        tenant_id: str,
        principal_id: str,
        job_id: str,
        worker_id: str,
        repository: str,
        base_commit_sha: str,
        proposal_sha256: str,
        patch_sha256: str,
        source_tree_sha256: str,
        profile_id: str,
        lifetime_seconds: int = 300,
        attempt_id: str | None = None,
        before_publish: Any | None = None,
    ) -> dict[str, Any]:
        """Issue nonce-bound manifest, persist it, then publish opaque metadata.

        Call only after the host control plane has confirmed the current proposed job
        and immutable repository snapshot. Human approval remains a later,
        digest-bound decision after signed validation evidence is collected. No caller-supplied command,
        patch, manifest, or queue payload is accepted by this method.
        """
        if before_publish is not None and not callable(before_publish):
            raise ValueError("before_publish must be callable when provided")
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        job = self._uuid(job_id, "job_id")
        manifest = self.issuer.issue(
            tenant_id=tenant,
            job_id=job,
            worker_id=worker_id,
            repository=repository,
            base_commit_sha=base_commit_sha,
            proposal_sha256=proposal_sha256,
            patch_sha256=patch_sha256,
            source_tree_sha256=source_tree_sha256,
            profile_id=profile_id,
            lifetime_seconds=lifetime_seconds,
            attempt_id=self._uuid(attempt_id, "attempt_id") if attempt_id is not None else None,
        )
        try:
            prepared = self.ledger.prepare(
                tenant_id=tenant,
                principal_id=principal,
                job_id=job,
                worker_id=worker_id,
                signed_manifest=manifest,
            )
        except Exception as exc:
            # The issuer has already consumed the one-time nonce. Never retry
            # this manifest; the next dispatch must use a fresh attempt/nonce.
            raise ValidationDispatchOrchestrationError(
                "signed manifest could not be persisted; issue a fresh attempt"
            ) from exc
        if before_publish is not None:
            try:
                # This is the only safe insertion point for external artifact
                # transfer: the attempt is durably prepared, but no queue
                # message can exist until the gate returns successfully.
                before_publish(prepared, manifest)
            except Exception as exc:
                raise ValidationDispatchOrchestrationError(
                    "prepared dispatch failed its pre-publication gate; do not reuse its attempt"
                ) from exc
        try:
            published = self.publisher.publish_prepared(
                tenant_id=tenant,
                principal_id=principal,
                dispatch=prepared,
            )
        except Exception as exc:
            raise ValidationDispatchOrchestrationError(
                "prepared validation dispatch could not be published; do not reuse its attempt"
            ) from exc
        result = {
            "tenant_id": tenant,
            "job_id": job,
            "attempt_id": prepared["attempt_id"],
            "worker_id": worker_id,
            "manifest_sha256": prepared["manifest_sha256"],
            "state": published["state"],
            "broker_message_id": published["broker_message_id"],
        }
        if isinstance(published.get("circleci_pipeline_id"), str):
            result["circleci_pipeline_id"] = published["circleci_pipeline_id"]
        return result
