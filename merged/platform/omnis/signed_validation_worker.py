"""Signed handoff from a disposable validation runner to the evidence collector.

This worker has no PostgreSQL dependency. A deployment supplies a narrowly
scoped nonce-consumption callback (normally backed by a trusted control-plane
capability endpoint), a scheduler public-key registry, and a worker signing key.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from .validation_protocol import (
    RESULT_SCHEMA,
    ValidationProtocolError,
    canonical_json,
    sha256_hex,
    sign_document,
    verify_manifest,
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
    """Verify a scheduler manifest, run one fixed profile, and sign its result."""

    def __init__(
        self,
        *,
        runner: DockerValidationRunner,
        worker_id: str,
        worker_private_key: Any,
        trusted_scheduler_keys: Mapping[str, bytes],
        expected_audience: str,
        allowed_profiles: Mapping[str, Mapping[str, str]],
        consume_nonce: Callable[[str, datetime], bool],
    ) -> None:
        if not isinstance(worker_id, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", worker_id
        ):
            raise ValueError("worker_id is invalid")
        if not isinstance(expected_audience, str) or not expected_audience.strip():
            raise ValueError("expected_audience is required")
        if not callable(consume_nonce):
            raise ValueError("a durable nonce-consumption callback is required")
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
        self.consume_nonce = consume_nonce

    def execute(
        self,
        *,
        manifest_document: dict[str, Any],
        repository_snapshot: str,
        patch: str,
        policy: ValidationPolicy,
    ) -> dict[str, Any]:
        """Consume the one-time capability, run, bind digests, and sign the result."""
        try:
            manifest = verify_manifest(
                manifest_document,
                self.trusted_scheduler_keys,
                expected_audience=self.expected_audience,
                allowed_profiles=self.allowed_profiles,
                consume_nonce=self.consume_nonce,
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

        started_at = datetime.now(timezone.utc)
        try:
            execution = self.runner.run(repository_snapshot, patch, policy)
        except ValidationWorkerError as exc:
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
        if not isinstance(report.get("output"), str):
            raise SignedValidationWorkerError("runner output is missing or malformed")

        # Docker CLI currently combines the container's attached streams. The
        # combined bounded stream is recorded in stdout_sha256; stderr is the
        # SHA-256 of an empty stream until the runner exposes separate pipes.
        combined_output = report["output"].encode("utf-8", errors="replace")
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
            "stdout_sha256": hashlib.sha256(combined_output).hexdigest(),
            "stderr_sha256": hashlib.sha256(b"").hexdigest(),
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
