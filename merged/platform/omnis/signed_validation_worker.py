"""Signed handoff from a disposable validation runner to the evidence collector.

The scheduler consumes the durable nonce before dispatch. The worker verifies
the scheduler signature and worker-specific audience offline; it has no
PostgreSQL dependency and no nonce-registry network dependency.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Mapping
import threading

from .validation_protocol import (
    RESULT_SCHEMA,
    ValidationProtocolError,
    canonical_json,
    sha256_hex,
    sign_document,
    verify_manifest_signature,
)
from .validation_worker import DockerValidationRunner, ValidationPolicy, ValidationWorkerError


class SignedValidationWorkerError(RuntimeError):
    """The signed worker handoff could not safely complete."""


def command_vector_sha256(policy: ValidationPolicy) -> str:
    """Digest the exact fixed argv vectors using the protocol canonical JSON."""
    if not isinstance(policy, ValidationPolicy):
        raise SignedValidationWorkerError("an operator-owned validation policy is required")
    return sha256_hex(canonical_json([list(argv) for argv in policy.commands]))


class SignedValidationWorker:
    """Verify a worker-targeted scheduler manifest, run one fixed profile, sign result."""

    def __init__(
        self,
        *,
        runner: DockerValidationRunner,
        worker_id: str,
        worker_private_key: Any,
        trusted_scheduler_keys: Mapping[str, bytes],
        expected_audience: str,
        allowed_profiles: Mapping[str, Mapping[str, str]],
    ) -> None:
        if not isinstance(worker_id, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", worker_id
        ):
            raise ValueError("worker_id is invalid")
        if not isinstance(expected_audience, str) or expected_audience != worker_id:
            raise ValueError("expected_audience must equal this worker's unique identity")
        if not isinstance(trusted_scheduler_keys, Mapping) or not trusted_scheduler_keys:
            raise ValueError("trusted scheduler keys are required")
        if not isinstance(allowed_profiles, Mapping) or not allowed_profiles:
            raise ValueError("server-owned execution profiles are required")
        self.runner = runner
        self.worker_id = worker_id
        self.worker_private_key = worker_private_key
        self.trusted_scheduler_keys = trusted_scheduler_keys
        self.expected_audience = expected_audience
        self.allowed_profiles = allowed_profiles

    def execute(
        self,
        *,
        manifest_document: dict[str, Any],
        repository_snapshot: str,
        patch: str,
        policy: ValidationPolicy,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Verify the dispatch envelope, run, bind digests, and sign the result."""
        try:
            manifest = verify_manifest_signature(
                manifest_document,
                self.trusted_scheduler_keys,
                expected_audience=self.expected_audience,
                allowed_profiles=self.allowed_profiles,
            )
        except ValidationProtocolError as exc:
            raise SignedValidationWorkerError("scheduler manifest verification failed") from exc

        profile = self.allowed_profiles[manifest["profile_id"]]
        image_match = re.search(r"@(?P<digest>sha256:[0-9a-f]{64})$", policy.image)
        if (
            policy.policy_id != manifest["profile_id"]
            or image_match is None
            or image_match.group("digest") != manifest["image_digest"]
            or command_vector_sha256(policy) != manifest["command_sha256"]
            or profile.get("profile_version") != manifest["profile_version"]
        ):
            raise SignedValidationWorkerError(
                "local worker policy does not exactly match the signed execution profile"
            )

        if not isinstance(patch, str):
            raise SignedValidationWorkerError("patch must be UTF-8 text")
        try:
            patch_digest = sha256_hex(patch.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise SignedValidationWorkerError("patch is not valid UTF-8 text") from exc
        if patch_digest != manifest["patch_sha256"]:
            raise SignedValidationWorkerError("patch digest differs from the signed manifest")

        started_at = datetime.now(timezone.utc)
        try:
            run_arguments = {
                "expected_patch_sha256": manifest["patch_sha256"],
                "expected_source_tree_sha256": manifest["source_tree_sha256"],
            }
            if cancel_event is not None:
                run_arguments["cancel_event"] = cancel_event
            execution = self.runner.run(
                repository_snapshot,
                patch,
                policy,
                **run_arguments,
            )
        except ValidationWorkerError as exc:
            if str(exc) in {
                "patch digest differs from signed manifest",
                "source snapshot digest differs from signed manifest",
            }:
                raise SignedValidationWorkerError(str(exc)) from exc
            raise SignedValidationWorkerError(
                "isolated runner failed; no successful result envelope was produced"
            ) from exc
        completed_at = datetime.now(timezone.utc)

        report = execution.report
        if not isinstance(report, dict):
            raise SignedValidationWorkerError("runner returned a malformed execution report")
        if execution.patch_sha256 != manifest["patch_sha256"]:
            raise SignedValidationWorkerError("executed patch digest differs from the signed manifest")
        if report.get("base_snapshot_sha256") != manifest["source_tree_sha256"]:
            raise SignedValidationWorkerError("source snapshot digest differs from the signed manifest")
        if execution.status not in {"passed", "failed", "blocked"}:
            raise SignedValidationWorkerError("runner returned an unsupported terminal status")
        stdout_digest = report.get("stdout_sha256")
        stderr_digest = report.get("stderr_sha256")
        if (
            not isinstance(stdout_digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", stdout_digest)
            or not isinstance(stderr_digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", stderr_digest)
        ):
            raise SignedValidationWorkerError("runner raw stdout/stderr digests are missing or malformed")
        result_payload = {
            "schema": RESULT_SCHEMA,
            "attempt_id": manifest["attempt_id"],
            "manifest_sha256": sha256_hex(canonical_json(manifest_document)),
            "worker_id": self.worker_id,
            "profile_id": manifest["profile_id"],
            "image_digest": manifest["image_digest"],
            "command_sha256": manifest["command_sha256"],
            "started_at": execution.started_at or started_at.isoformat(),
            "completed_at": execution.completed_at or completed_at.isoformat(),
            "status": execution.status,
            "exit_code": execution.exit_code,
            "stdout_sha256": stdout_digest,
            "stderr_sha256": stderr_digest,
            "cleanup_verified": True,
        }
        try:
            return sign_document(
                result_payload,
                self.worker_private_key,
                purpose="omnis-validation-result",
            )
        except ValidationProtocolError as exc:
            raise SignedValidationWorkerError("unable to sign validation result") from exc
