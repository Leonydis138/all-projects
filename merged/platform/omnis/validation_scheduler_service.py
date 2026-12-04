"""Trusted service that binds approved proposal records to immutable source artifacts."""
from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from .engineering_jobs import EngineeringJobStore
from .repository_intake import ValidationRepositorySnapshotIntake
from .validation_artifacts import FilesystemValidationArtifactStore
from .validation_dispatch_orchestrator import ValidationDispatchOrchestrator


class ValidationSchedulerServiceError(RuntimeError):
    """A proposal could not be safely staged and dispatched."""


class ValidationSchedulerService:
    """Fetch proposal state from PostgreSQL, stage immutable source, then dispatch.

    No repository, patch, base ref, or digest is accepted from the caller. Those
    values are loaded from the tenant-scoped engineering job and independently
    recomputed by the repository-intake service before a signed attempt exists.
    """

    def __init__(
        self,
        *,
        job_store: EngineeringJobStore,
        repository_intake: ValidationRepositorySnapshotIntake,
        artifact_store: FilesystemValidationArtifactStore,
        orchestrator: ValidationDispatchOrchestrator,
        artifact_uploader: Any | None = None,
    ) -> None:
        if not callable(getattr(job_store, "get", None)):
            raise ValueError("tenant-scoped engineering job store is required")
        if not callable(getattr(repository_intake, "stage", None)):
            raise ValueError("immutable repository snapshot intake is required")
        if not callable(getattr(artifact_store, "put", None)):
            raise ValueError("private validation artifact store is required")
        if not callable(getattr(orchestrator, "dispatch", None)):
            raise ValueError("signed validation dispatch orchestrator is required")
        self.job_store = job_store
        self.repository_intake = repository_intake
        self.artifact_store = artifact_store
        if artifact_uploader is not None and not callable(artifact_uploader):
            raise ValueError("scheduler artifact uploader must be callable when configured")
        self.orchestrator = orchestrator
        self.artifact_uploader = artifact_uploader

    @staticmethod
    def _uuid(value: str, field: str) -> str:
        if not isinstance(value, str):
            raise ValidationSchedulerServiceError(f"{field} must be a canonical UUID")
        try:
            normalized = str(UUID(value))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValidationSchedulerServiceError(f"{field} must be a canonical UUID") from exc
        if normalized != value:
            raise ValidationSchedulerServiceError(f"{field} must be a canonical UUID")
        return normalized

    def dispatch_job(
        self,
        *,
        tenant_id: str,
        principal_id: str,
        job_id: str,
        worker_id: str,
        profile_id: str,
        lifetime_seconds: int = 300,
    ) -> dict[str, Any]:
        """Dispatch only the current persisted proposal and exact immutable base."""
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        job = self._uuid(job_id, "job_id")

        issuer = getattr(self.orchestrator, "issuer", None)
        if issuer is None:
            raise ValidationSchedulerServiceError("trusted scheduler issuer is unavailable")
        if not isinstance(worker_id, str) or worker_id not in set(
            getattr(issuer, "trusted_worker_ids", {}).values()
        ):
            raise ValidationSchedulerServiceError("worker identity is not registered")
        if not isinstance(profile_id, str) or profile_id not in getattr(issuer, "allowed_profiles", {}):
            raise ValidationSchedulerServiceError("execution profile is not allowlisted")
        if isinstance(lifetime_seconds, bool) or not isinstance(lifetime_seconds, int) or not 1 <= lifetime_seconds <= 900:
            raise ValidationSchedulerServiceError("manifest lifetime must be between 1 and 900 seconds")

        record = self.job_store.get(tenant, principal, job)
        if (
            not isinstance(record, dict)
            or record.get("tenant_id") != tenant
            or record.get("job_id") != job
            or record.get("status") != "proposed"
        ):
            raise ValidationSchedulerServiceError("only a current proposed engineering job can be dispatched")
        proposal = record.get("proposal")
        try:
            normalized, proposal_digest = EngineeringJobStore.validate_proposal(proposal)
        except Exception as exc:
            raise ValidationSchedulerServiceError("persisted engineering proposal is malformed") from exc
        if proposal_digest != record.get("proposal_sha256"):
            raise ValidationSchedulerServiceError("persisted proposal digest does not match its canonical content")

        staged = self.repository_intake.stage(
            repository=normalized["repository"],
            base_ref=normalized["base_ref"],
            patch=normalized["patch"],
        )
        attempt_id = str(uuid4())
        try:
            self.artifact_store.put(
                attempt_id=attempt_id,
                snapshot_path=staged.snapshot_path,
                patch=normalized["patch"],
                expected_source_tree_sha256=staged.source_tree_sha256,
                expected_patch_sha256=staged.patch_sha256,
            )
            try:
                dispatch_arguments = {
                    "tenant_id": tenant,
                    "principal_id": principal,
                    "job_id": job,
                    "worker_id": worker_id,
                    "repository": normalized["repository"],
                    "base_commit_sha": staged.base_commit_sha,
                    "proposal_sha256": proposal_digest,
                    "patch_sha256": staged.patch_sha256,
                    "source_tree_sha256": staged.source_tree_sha256,
                    "profile_id": profile_id,
                    "lifetime_seconds": lifetime_seconds,
                    "attempt_id": attempt_id,
                }
                if self.artifact_uploader is not None:
                    def upload_before_publish(prepared, signed_manifest):
                        artifact = self.artifact_store.get(
                            attempt_id,
                            expected_source_tree_sha256=staged.source_tree_sha256,
                            expected_patch_sha256=staged.patch_sha256,
                        )
                        receipts = self.artifact_uploader(
                            attempt_id=attempt_id,
                            worker_id=worker_id,
                            artifact=artifact,
                            prepared=prepared,
                            signed_manifest=signed_manifest,
                        )
                        ledger = getattr(self.orchestrator, "ledger", None)
                        recorder = getattr(ledger, "record_artifact_receipts", None)
                        if not callable(recorder):
                            raise ValidationSchedulerServiceError(
                                "durable artifact receipt ledger capability is unavailable"
                            )
                        recorder(
                            tenant_id=tenant,
                            principal_id=principal,
                            attempt_id=attempt_id,
                            receipts=receipts,
                        )
                    dispatch_arguments["before_publish"] = upload_before_publish
                result = self.orchestrator.dispatch(**dispatch_arguments)
            except Exception as exc:
                # The orchestrator may have persisted the dispatch or published
                # its queue message before an acknowledgement/transport failure.
                # Treat the outcome as uncertain and retain the artifact for
                # worker access and operator reconciliation. Never infer that a
                # failed call means no dispatch exists.
                raise ValidationSchedulerServiceError(
                    "validation dispatch outcome is uncertain; artifact retained for reconciliation; "
                    "the attempt must not be reused"
                ) from exc
            return {
                **result,
                "artifact_id": attempt_id,
                "base_ref": normalized["base_ref"],
                "base_commit_sha": staged.base_commit_sha,
                "source_tree_sha256": staged.source_tree_sha256,
                "patch_sha256": staged.patch_sha256,
            }
        finally:
            staged.close()

    def get_artifact(
        self, *, tenant_id: str, principal_id: str, attempt_id: str
    ):
        """Read an artifact only while its dispatch is published or running."""
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        attempt = self._uuid(attempt_id, "attempt_id")
        ledger = getattr(self.orchestrator, "ledger", None)
        getter = getattr(ledger, "get", None)
        if not callable(getter):
            raise ValidationSchedulerServiceError("tenant-scoped dispatch reader is unavailable")
        dispatch = getter(tenant_id=tenant, principal_id=principal, attempt_id=attempt)
        if dispatch.get("state") not in {"published", "running"}:
            raise ValidationSchedulerServiceError("artifact is not available for a live dispatch")
        return self.artifact_store.get(attempt)

    def delete_artifact(
        self, *, tenant_id: str, principal_id: str, attempt_id: str
    ) -> None:
        """Delete an artifact only after its dispatch is terminal or abandoned."""
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        attempt = self._uuid(attempt_id, "attempt_id")
        ledger = getattr(self.orchestrator, "ledger", None)
        getter = getattr(ledger, "get", None)
        if not callable(getter):
            raise ValidationSchedulerServiceError("tenant-scoped dispatch reader is unavailable")
        dispatch = getter(tenant_id=tenant, principal_id=principal, attempt_id=attempt)
        if dispatch.get("state") not in {
            "passed", "failed", "blocked", "cancelled", "timed_out",
            "infrastructure_error", "abandoned",
        }:
            raise ValidationSchedulerServiceError("artifact cannot be deleted before terminal dispatch")
        self.artifact_store.delete(attempt)
