"""Tests for trusted persisted-proposal to immutable-artifact scheduling."""
from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from uuid import uuid4

import pytest

from omnis.engineering_jobs import EngineeringJobStore
from omnis.repository_intake import StagedRepositorySnapshot
from omnis.validation_artifacts import FilesystemValidationArtifactStore, ValidationArtifactError
from omnis.validation_scheduler_service import (
    ValidationSchedulerService,
    ValidationSchedulerServiceError,
)
from omnis.validation_worker import DockerValidationRunner


TENANT = "00000000-0000-4000-8000-000000000001"
PRINCIPAL = "00000000-0000-4000-8000-000000000002"
JOB_ID = "00000000-0000-4000-8000-000000000003"
WORKER = "worker-vm-17"
PROFILE = "python-ci"
PATCH = "diff --git a/app.py b/app.py\n+print('validated')\n"


def proposal():
    return {
        "title": "Test proposal",
        "objective": "Validate a persisted patch against an immutable repository snapshot.",
        "repository": "owner/repo",
        "base_ref": "main",
        "plan": ["Run constrained validation"],
        "patch": PATCH,
    }


class FakeJobStore:
    def __init__(self, status="proposed", digest=None):
        normalized, calculated = EngineeringJobStore.validate_proposal(proposal())
        self.record = {
            "tenant_id": TENANT,
            "job_id": JOB_ID,
            "status": status,
            "proposal": normalized,
            "proposal_sha256": digest or calculated,
        }
        self.calls = []

    def get(self, tenant_id, principal_id, job_id):
        self.calls.append((tenant_id, principal_id, job_id))
        return self.record


class FakeIntake:
    def __init__(self):
        self.calls = []
        self.last_stage = None

    def stage(self, *, repository, base_ref, patch):
        self.calls.append((repository, base_ref, patch))
        temporary = tempfile.TemporaryDirectory(prefix="omnis-service-test-")
        path = Path(temporary.name) / "snapshot"
        path.mkdir(mode=0o700)
        (path / "app.py").write_text("print('trusted')\n", encoding="utf-8")
        source_digest = DockerValidationRunner._snapshot_digest(path)
        patch_digest = hashlib.sha256(patch.encode()).hexdigest()
        self.last_stage = StagedRepositorySnapshot(
            repository=repository,
            base_ref=base_ref,
            base_commit_sha="a" * 40,
            source_tree_sha256=source_digest,
            patch_sha256=patch_digest,
            snapshot_path=path,
            _temporary_directory=temporary,
        )
        return self.last_stage


class FakeIssuer:
    trusted_worker_ids = {"key-id": WORKER}
    allowed_profiles = {PROFILE: {}}


class FakeLedger:
    def __init__(self):
        self.state = "prepared"
        self.receipts = []
        self.fail_receipt_recording = False

    def get(self, **kwargs):
        return {"state": self.state}

    def record_artifact_receipts(self, **kwargs):
        if self.fail_receipt_recording:
            raise RuntimeError("receipt database unavailable")
        assert self.state == "prepared"
        self.receipts.append(kwargs)


class FakeOrchestrator:
    def __init__(self, fail=False):
        self.issuer = FakeIssuer()
        self.ledger = FakeLedger()
        self.fail = fail
        self.calls = []

    def dispatch(self, **kwargs):
        self.calls.append(kwargs)
        before_publish = kwargs.get("before_publish")
        if before_publish is not None:
            before_publish(
                {"attempt_id": kwargs["attempt_id"], "worker_id": kwargs["worker_id"], "state": "prepared"},
                {"payload": {"attempt_id": kwargs["attempt_id"]}},
            )
        if self.fail:
            raise RuntimeError("dispatch failed")
        self.ledger.state = "published"
        return {
            "tenant_id": kwargs["tenant_id"],
            "job_id": kwargs["job_id"],
            "attempt_id": kwargs["attempt_id"],
            "state": "published",
            "manifest_sha256": "b" * 64,
            "broker_message_id": "queue-id",
        }


def service(tmp_path, *, status="proposed", digest=None, fail=False):
    jobs = FakeJobStore(status=status, digest=digest)
    intake = FakeIntake()
    artifacts = FilesystemValidationArtifactStore(tmp_path / "artifacts")
    orchestrator = FakeOrchestrator(fail=fail)
    return (
        ValidationSchedulerService(
            job_store=jobs,
            repository_intake=intake,
            artifact_store=artifacts,
            orchestrator=orchestrator,
        ),
        jobs, intake, artifacts, orchestrator,
    )


def test_scheduler_service_uses_persisted_proposal_and_stores_artifact(tmp_path):
    scheduler, jobs, intake, artifacts, orchestrator = service(tmp_path)
    result = scheduler.dispatch_job(
        tenant_id=TENANT, principal_id=PRINCIPAL, job_id=JOB_ID,
        worker_id=WORKER, profile_id=PROFILE,
    )
    assert jobs.calls == [(TENANT, PRINCIPAL, JOB_ID)]
    assert intake.calls == [("owner/repo", "main", PATCH)]
    assert orchestrator.calls[0]["repository"] == "owner/repo"
    assert orchestrator.calls[0]["attempt_id"] == result["artifact_id"]
    artifact = scheduler.get_artifact(
        tenant_id=TENANT, principal_id=PRINCIPAL, attempt_id=result["artifact_id"]
    )
    assert artifact.patch == PATCH
    assert artifact.patch_sha256 == result["patch_sha256"]
    assert artifact.source_tree_sha256 == result["source_tree_sha256"]
    assert result["state"] == "published"


def test_scheduler_service_refuses_decided_jobs_before_intake(tmp_path):
    scheduler, _, intake, _, orchestrator = service(tmp_path, status="approved")
    with pytest.raises(ValidationSchedulerServiceError, match="proposed"):
        scheduler.dispatch_job(
            tenant_id=TENANT, principal_id=PRINCIPAL, job_id=JOB_ID,
            worker_id=WORKER, profile_id=PROFILE,
        )
    assert intake.calls == []
    assert orchestrator.calls == []


def test_scheduler_service_refuses_proposal_digest_mismatch(tmp_path):
    scheduler, _, intake, _, orchestrator = service(tmp_path, digest="0" * 64)
    with pytest.raises(ValidationSchedulerServiceError, match="proposal digest"):
        scheduler.dispatch_job(
            tenant_id=TENANT, principal_id=PRINCIPAL, job_id=JOB_ID,
            worker_id=WORKER, profile_id=PROFILE,
        )
    assert intake.calls == []
    assert orchestrator.calls == []


def test_scheduler_service_retains_artifact_when_dispatch_outcome_is_uncertain(tmp_path):
    scheduler, _, _, artifacts, _ = service(tmp_path, fail=True)
    with pytest.raises(
        ValidationSchedulerServiceError,
        match="outcome is uncertain.*artifact retained.*must not be reused",
    ):
        scheduler.dispatch_job(
            tenant_id=TENANT, principal_id=PRINCIPAL, job_id=JOB_ID,
            worker_id=WORKER, profile_id=PROFILE,
        )
    attempt_ids = [p.name for p in (tmp_path / "artifacts").iterdir()]
    assert len(attempt_ids) == 1
    assert artifacts.get(attempt_ids[0]).patch == PATCH


def test_scheduler_service_rejects_untrusted_worker_or_profile_before_database(tmp_path):
    scheduler, jobs, intake, _, orchestrator = service(tmp_path)
    with pytest.raises(ValidationSchedulerServiceError, match="worker"):
        scheduler.dispatch_job(
            tenant_id=TENANT, principal_id=PRINCIPAL, job_id=JOB_ID,
            worker_id="untrusted-worker", profile_id=PROFILE,
        )
    with pytest.raises(ValidationSchedulerServiceError, match="profile"):
        scheduler.dispatch_job(
            tenant_id=TENANT, principal_id=PRINCIPAL, job_id=JOB_ID,
            worker_id=WORKER, profile_id="untrusted-profile",
        )
    assert jobs.calls == []
    assert intake.calls == []
    assert orchestrator.calls == []


def test_scheduler_service_allows_artifact_deletion_only_after_terminal_dispatch(tmp_path):
    scheduler, _, _, artifacts, orchestrator = service(tmp_path)
    result = scheduler.dispatch_job(
        tenant_id=TENANT, principal_id=PRINCIPAL, job_id=JOB_ID,
        worker_id=WORKER, profile_id=PROFILE,
    )
    with pytest.raises(ValidationSchedulerServiceError, match="before terminal"):
        scheduler.delete_artifact(
            tenant_id=TENANT, principal_id=PRINCIPAL, attempt_id=result["attempt_id"]
        )
    orchestrator.ledger.state = "infrastructure_error"
    scheduler.delete_artifact(
        tenant_id=TENANT, principal_id=PRINCIPAL, attempt_id=result["attempt_id"]
    )
    with pytest.raises(ValidationArtifactError, match="does not exist"):
        artifacts.get(result["attempt_id"])


def test_scheduler_service_uploads_verified_artifacts_before_dispatch_publish(tmp_path):
    jobs = FakeJobStore()
    intake = FakeIntake()
    artifacts = FilesystemValidationArtifactStore(tmp_path / "artifacts")
    orchestrator = FakeOrchestrator()
    uploads = []

    def uploader(**kwargs):
        uploads.append(kwargs)
        attempt = kwargs["attempt_id"]
        return {
            "snapshot.tar": {
                "attempt_id": attempt, "artifact_name": "snapshot.tar",
                "sha256": "a" * 64, "size_bytes": 1024,
            },
            "patch.diff": {
                "attempt_id": attempt, "artifact_name": "patch.diff",
                "sha256": "b" * 64, "size_bytes": 128,
            },
        }

    scheduler = ValidationSchedulerService(
        job_store=jobs,
        repository_intake=intake,
        artifact_store=artifacts,
        orchestrator=orchestrator,
        artifact_uploader=uploader,
    )
    result = scheduler.dispatch_job(
        tenant_id=TENANT, principal_id=PRINCIPAL, job_id=JOB_ID,
        worker_id=WORKER, profile_id=PROFILE,
    )
    assert result["state"] == "published"
    assert len(uploads) == 1
    uploaded = uploads[0]
    assert uploaded["attempt_id"] == result["attempt_id"]
    assert uploaded["worker_id"] == WORKER
    assert uploaded["prepared"]["state"] == "prepared"
    assert uploaded["signed_manifest"]["payload"]["attempt_id"] == result["attempt_id"]
    assert uploaded["artifact"].source_tree_sha256 == result["source_tree_sha256"]
    assert uploaded["artifact"].patch_sha256 == result["patch_sha256"]
    assert len(orchestrator.ledger.receipts) == 1
    persisted = orchestrator.ledger.receipts[0]
    assert persisted["attempt_id"] == result["attempt_id"]
    assert set(persisted["receipts"]) == {"snapshot.tar", "patch.diff"}


def test_scheduler_service_does_not_publish_when_artifact_upload_fails(tmp_path):
    jobs = FakeJobStore()
    intake = FakeIntake()
    artifacts = FilesystemValidationArtifactStore(tmp_path / "artifacts")
    orchestrator = FakeOrchestrator()

    def uploader(**_kwargs):
        raise RuntimeError("receipt mismatch")

    scheduler = ValidationSchedulerService(
        job_store=jobs,
        repository_intake=intake,
        artifact_store=artifacts,
        orchestrator=orchestrator,
        artifact_uploader=uploader,
    )
    with pytest.raises(ValidationSchedulerServiceError, match="outcome is uncertain"):
        scheduler.dispatch_job(
            tenant_id=TENANT, principal_id=PRINCIPAL, job_id=JOB_ID,
            worker_id=WORKER, profile_id=PROFILE,
        )
    assert len(orchestrator.calls) == 1
    assert "before_publish" in orchestrator.calls[0]
    assert orchestrator.ledger.state == "prepared"

def test_scheduler_service_does_not_publish_when_receipt_persistence_fails(tmp_path):
    jobs = FakeJobStore()
    intake = FakeIntake()
    artifacts = FilesystemValidationArtifactStore(tmp_path / "artifacts")
    orchestrator = FakeOrchestrator()
    orchestrator.ledger.fail_receipt_recording = True

    def uploader(**kwargs):
        attempt = kwargs["attempt_id"]
        return {
            "snapshot.tar": {
                "attempt_id": attempt, "artifact_name": "snapshot.tar",
                "sha256": "a" * 64, "size_bytes": 1024,
            },
            "patch.diff": {
                "attempt_id": attempt, "artifact_name": "patch.diff",
                "sha256": "b" * 64, "size_bytes": 128,
            },
        }

    scheduler = ValidationSchedulerService(
        job_store=jobs,
        repository_intake=intake,
        artifact_store=artifacts,
        orchestrator=orchestrator,
        artifact_uploader=uploader,
    )
    with pytest.raises(ValidationSchedulerServiceError, match="outcome is uncertain"):
        scheduler.dispatch_job(
            tenant_id=TENANT, principal_id=PRINCIPAL, job_id=JOB_ID,
            worker_id=WORKER, profile_id=PROFILE,
        )
    assert orchestrator.ledger.state == "prepared"

