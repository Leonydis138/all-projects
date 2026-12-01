"""Tests for the scheduler-to-worker signed validation handoff."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from omnis.signed_validation_worker import (
    SignedValidationWorker,
    SignedValidationWorkerError,
    command_vector_sha256,
)
from omnis.validation_protocol import (
    MANIFEST_SCHEMA,
    key_id_for_public_key,
    public_key_bytes,
    sign_document,
    verify_manifest,
    verify_result,
)
from omnis.validation_worker import ValidationPolicy, ValidationWorkerError


IMAGE_DIGEST = "sha256:" + "a" * 64
COMMANDS = (("python", "-m", "pytest", "-q"),)
POLICY = ValidationPolicy(
    "python-ci",
    "ghcr.io/example/omnis-validator@" + IMAGE_DIGEST,
    COMMANDS,
)


class FakeRunner:
    def __init__(self, *, patch_digest=None, snapshot_digest=None, status="passed"):
        self.calls = []
        self.patch_digest = patch_digest
        self.snapshot_digest = snapshot_digest
        self.status = status

    def run(
        self, snapshot, patch, policy, *,
        expected_patch_sha256=None, expected_source_tree_sha256=None,
        cancel_event=None,
    ):
        actual_patch_digest = hashlib.sha256(patch.encode("utf-8")).hexdigest()
        if expected_patch_sha256 is not None and actual_patch_digest != expected_patch_sha256:
            raise ValidationWorkerError("patch digest differs from signed manifest")
        if expected_source_tree_sha256 is not None and self.snapshot_digest != expected_source_tree_sha256:
            raise ValidationWorkerError("source snapshot digest differs from signed manifest")
        self.calls.append((snapshot, patch, policy, cancel_event))
        return SimpleNamespace(
            status=self.status,
            exit_code=0 if self.status == "passed" else 1,
            patch_sha256=self.patch_digest,
            started_at=datetime.now(timezone.utc).isoformat(),
            completed_at=datetime.now(timezone.utc).isoformat(),
            report={
                "base_snapshot_sha256": self.snapshot_digest,
                "stdout": "3 tests passed",
                "stderr": "",
                "stdout_sha256": hashlib.sha256(b"3 tests passed").hexdigest(),
                "stderr_sha256": hashlib.sha256(b"").hexdigest(),
            },
        )


def fixture(*, patch="diff --git a/a b/a\n+safe\n"):
    scheduler_key = Ed25519PrivateKey.generate()
    worker_key = Ed25519PrivateKey.generate()
    scheduler_public = public_key_bytes(scheduler_key)
    worker_public = public_key_bytes(worker_key)
    scheduler_id = key_id_for_public_key(scheduler_public)
    worker_key_id = key_id_for_public_key(worker_public)
    now = datetime.now(timezone.utc)
    patch_digest = hashlib.sha256(patch.encode()).hexdigest()
    snapshot_digest = hashlib.sha256(b"trusted-snapshot").hexdigest()
    profile = {
        "profile_version": "1.0.0",
        "image_digest": IMAGE_DIGEST,
        "command_sha256": command_vector_sha256(POLICY),
    }
    payload = {
        "schema": MANIFEST_SCHEMA,
        "attempt_id": str(uuid4()),
        "tenant_id": str(uuid4()),
        "job_id": str(uuid4()),
        "proposal_sha256": hashlib.sha256(b"proposal").hexdigest(),
        "patch_sha256": patch_digest,
        "repository": "owner/repo",
        "base_commit_sha": "b" * 40,
        "source_tree_sha256": snapshot_digest,
        "profile_id": "python-ci",
        **profile,
        "issued_at": (now - timedelta(seconds=2)).isoformat(),
        "expires_at": (now + timedelta(minutes=5)).isoformat(),
        "audience": "worker-vm-01",
        "nonce": "n" * 48,
    }
    manifest = sign_document(payload, scheduler_key, purpose="omnis-validation-manifest")
    runner = FakeRunner(patch_digest=patch_digest, snapshot_digest=snapshot_digest)
    worker = SignedValidationWorker(
        runner=runner,
        worker_id="worker-vm-01",
        worker_private_key=worker_key,
        trusted_scheduler_keys={scheduler_id: scheduler_public},
        expected_audience="worker-vm-01",
        allowed_profiles={"python-ci": profile},
    )
    return worker, runner, manifest, patch, worker_public, worker_key_id, scheduler_public, scheduler_id


def test_scheduler_consumes_durable_nonce_before_worker_dispatch():
    worker, runner, manifest, patch, worker_public, worker_key_id, scheduler_public, scheduler_id = fixture()
    consumed = []
    verified = verify_manifest(
        manifest,
        {scheduler_id: scheduler_public},
        expected_audience="worker-vm-01",
        allowed_profiles=worker.allowed_profiles,
        consume_nonce=lambda nonce, expiry: consumed.append((nonce, expiry)) or True,
    )
    assert verified["attempt_id"] == manifest["payload"]["attempt_id"]
    assert consumed and consumed[0][0] == manifest["payload"]["nonce"]
    assert runner.calls == []


def test_worker_runs_targeted_profile_and_returns_verifiable_signature():
    worker, runner, manifest, patch, worker_public, worker_key_id, scheduler_public, scheduler_id = fixture()
    result = worker.execute(
        manifest_document=manifest,
        repository_snapshot="/immutable/snapshot",
        patch=patch,
        policy=POLICY,
    )
    verified = verify_result(
        result,
        {worker_key_id: worker_public},
        manifest_document=manifest,
        trusted_scheduler_keys={scheduler_id: scheduler_public},
        trusted_worker_ids={worker_key_id: "worker-vm-01"},
        expected_audience="worker-vm-01",
        allowed_profiles=worker.allowed_profiles,
    )
    assert verified["status"] == "passed"
    assert verified["cleanup_verified"] is True
    assert verified["stderr_sha256"] == hashlib.sha256(b"").hexdigest()
    assert len(runner.calls) == 1


def test_invalid_manifest_never_starts_runner():
    worker, runner, manifest, patch, *_ = fixture()
    manifest["payload"]["job_id"] = str(uuid4())
    with pytest.raises(SignedValidationWorkerError, match="manifest verification"):
        worker.execute(
            manifest_document=manifest,
            repository_snapshot="/immutable/snapshot",
            patch=patch,
            policy=POLICY,
        )
    assert runner.calls == []


def test_manifest_for_another_worker_is_rejected_before_runner():
    worker, runner, manifest, patch, *_ = fixture()
    other_worker = SignedValidationWorker(
        runner=runner,
        worker_id="worker-vm-02",
        worker_private_key=worker.worker_private_key,
        trusted_scheduler_keys=worker.trusted_scheduler_keys,
        expected_audience="worker-vm-02",
        allowed_profiles=worker.allowed_profiles,
    )
    with pytest.raises(SignedValidationWorkerError, match="manifest verification"):
        other_worker.execute(
            manifest_document=manifest,
            repository_snapshot="/immutable/snapshot",
            patch=patch,
            policy=POLICY,
        )
    assert runner.calls == []


def test_policy_mismatch_is_rejected_before_runner():
    worker, runner, manifest, patch, *_ = fixture()
    other = ValidationPolicy(
        "python-ci",
        "ghcr.io/example/omnis-validator@sha256:" + "c" * 64,
        COMMANDS,
    )
    with pytest.raises(SignedValidationWorkerError, match="policy"):
        worker.execute(
            manifest_document=manifest,
            repository_snapshot="/immutable/snapshot",
            patch=patch,
            policy=other,
        )
    assert runner.calls == []


def test_patch_digest_mismatch_never_returns_signed_result():
    worker, runner, manifest, patch, *_ = fixture()
    runner.patch_digest = "0" * 64
    with pytest.raises(SignedValidationWorkerError, match="patch digest"):
        worker.execute(
            manifest_document=manifest,
            repository_snapshot="/immutable/snapshot",
            patch=patch,
            policy=POLICY,
        )


def test_nonpassing_runner_status_is_signed_as_terminal_evidence():
    worker, runner, manifest, patch, *_ = fixture()
    runner.status = "failed"
    result = worker.execute(
        manifest_document=manifest,
        repository_snapshot="/immutable/snapshot",
        patch=patch,
        policy=POLICY,
    )
    assert result["payload"]["status"] == "failed"
    assert result["payload"]["cleanup_verified"] is True


def test_source_snapshot_mismatch_never_returns_signed_result():
    worker, runner, manifest, patch, *_ = fixture()
    runner.snapshot_digest = "0" * 64
    with pytest.raises(SignedValidationWorkerError, match="source snapshot digest"):
        worker.execute(
            manifest_document=manifest,
            repository_snapshot="/immutable/snapshot",
            patch=patch,
            policy=POLICY,
        )
    assert runner.calls == []


def test_patch_input_digest_mismatch_is_rejected_before_runner():
    worker, runner, manifest, patch, *_ = fixture()
    with pytest.raises(SignedValidationWorkerError, match="patch digest"):
        worker.execute(
            manifest_document=manifest,
            repository_snapshot="/immutable/snapshot",
            patch=patch + "# tampered after signing",
            policy=POLICY,
        )
    assert runner.calls == []


def test_worker_propagates_shutdown_cancellation_to_isolated_runner():
    import threading

    worker, runner, manifest, patch, *_ = fixture()
    cancel_event = threading.Event()
    signed_result = worker.execute(
        manifest_document=manifest,
        repository_snapshot="/immutable/snapshot",
        patch=patch,
        policy=POLICY,
        cancel_event=cancel_event,
    )
    assert signed_result["payload"]["status"] == "passed"
    assert runner.calls[0][3] is cancel_event
