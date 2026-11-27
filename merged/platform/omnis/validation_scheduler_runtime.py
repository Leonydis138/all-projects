"""Fail-closed wiring for the trusted OMNIS validation scheduler.

This module is for a separate operator-owned scheduler process. It is not
mounted into the FastAPI application and never exposes a dispatch HTTP route.
The low-level orchestrator builder accepts trusted snapshot metadata; the full
service builder composes persisted proposal retrieval, immutable GitHub intake,
private attempt-scoped artifacts, signing, ledger persistence, and queue publish.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
from typing import Mapping
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .engineering_jobs import EngineeringJobStore
from .postgres_validation_dispatch import PostgresValidationDispatchLedger
from .postgres_validation_nonce import PostgresValidationNonceRegistry
from .postgres_validation_queue import PostgresValidationQueue
from .signed_validation_scheduler import ValidationDispatchIssuer
from .validation_dispatch_orchestrator import ValidationDispatchOrchestrator
from .validation_dispatch_publisher import ValidationDispatchPublisher
from .repository_intake import GitHubArchiveProvider, ValidationRepositorySnapshotIntake
from .validation_artifacts import FilesystemValidationArtifactStore
from .validation_scheduler_service import ValidationSchedulerService
from .postgres_validation_queue import PostgresValidationQueue
from .validation_queue_consumer import ValidationQueueConsumer, ValidationWorkerTransport

_ENABLED = "OMNIS_VALIDATION_SCHEDULER_ENABLED"
_DSN = "OMNIS_VALIDATION_SCHEDULER_DATABASE_URL"
_PRINCIPAL = "OMNIS_VALIDATION_SCHEDULER_PRINCIPAL_ID"
_PRIVATE_KEY = "OMNIS_VALIDATION_SCHEDULER_PRIVATE_KEY_B64"
_PROFILES = "OMNIS_VALIDATION_SCHEDULER_ALLOWED_PROFILES_JSON"
_REPOSITORIES = "OMNIS_VALIDATION_SCHEDULER_ALLOWED_REPOSITORIES_JSON"
_WORKERS = "OMNIS_VALIDATION_SCHEDULER_WORKER_IDS_JSON"
_REQUIRED = (_DSN, _PRINCIPAL, _PRIVATE_KEY, _PROFILES, _REPOSITORIES, _WORKERS)
_WORKER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


class ValidationSchedulerRuntimeConfigurationError(ValueError):
    """The isolated scheduler was enabled with incomplete or unsafe settings."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _json_object(raw: str, name: str) -> dict[str, object]:
    try:
        value = json.loads(raw, object_pairs_hook=_unique_object)
    except (TypeError, ValueError) as exc:
        raise ValidationSchedulerRuntimeConfigurationError(f"{name} must be valid JSON without duplicate keys") from exc
    if not isinstance(value, dict) or not value:
        raise ValidationSchedulerRuntimeConfigurationError(f"{name} must be a non-empty JSON object")
    if any(not isinstance(key, str) or not key for key in value):
        raise ValidationSchedulerRuntimeConfigurationError(f"{name} contains an invalid key")
    return value


def _private_key(raw: str) -> Ed25519PrivateKey:
    if not isinstance(raw, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", raw):
        raise ValidationSchedulerRuntimeConfigurationError(
            f"{_PRIVATE_KEY} must be a canonical unpadded base64url Ed25519 seed"
        )
    try:
        padded = raw + "=" * (-len(raw) % 4)
        seed = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise ValidationSchedulerRuntimeConfigurationError("scheduler signing key encoding is invalid") from exc
    canonical = base64.urlsafe_b64encode(seed).decode("ascii").rstrip("=")
    if canonical != raw or len(seed) != 32:
        raise ValidationSchedulerRuntimeConfigurationError("scheduler signing key must decode to exactly 32 bytes")
    try:
        return Ed25519PrivateKey.from_private_bytes(seed)
    except ValueError as exc:
        raise ValidationSchedulerRuntimeConfigurationError("scheduler signing key is invalid") from exc


def _profiles(raw: str) -> dict[str, dict[str, str]]:
    values = _json_object(raw, _PROFILES)
    required = {"profile_version", "image_digest", "command_sha256"}
    result: dict[str, dict[str, str]] = {}
    for profile_id, profile in values.items():
        if not isinstance(profile_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}", profile_id):
            raise ValidationSchedulerRuntimeConfigurationError("validation profile ID is invalid")
        if not isinstance(profile, dict) or set(profile) != required:
            raise ValidationSchedulerRuntimeConfigurationError(
                "each validation profile must contain exactly profile_version, image_digest, and command_sha256"
            )
        version = profile.get("profile_version")
        image_digest = profile.get("image_digest")
        command_digest = profile.get("command_sha256")
        if not isinstance(version, str) or not 1 <= len(version) <= 64:
            raise ValidationSchedulerRuntimeConfigurationError("validation profile version is invalid")
        if not isinstance(image_digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_digest):
            raise ValidationSchedulerRuntimeConfigurationError("validation profile image digest is invalid")
        if not isinstance(command_digest, str) or not _SHA256.fullmatch(command_digest):
            raise ValidationSchedulerRuntimeConfigurationError("validation profile command digest is invalid")
        result[profile_id] = {
            "profile_version": version,
            "image_digest": image_digest,
            "command_sha256": command_digest,
        }
    return result


def _repositories(raw: str) -> set[str]:
    try:
        values = json.loads(raw, object_pairs_hook=_unique_object)
    except (TypeError, ValueError) as exc:
        raise ValidationSchedulerRuntimeConfigurationError(f"{_REPOSITORIES} must be valid JSON without duplicate keys") from exc
    if not isinstance(values, list) or not values:
        raise ValidationSchedulerRuntimeConfigurationError(f"{_REPOSITORIES} must be a non-empty JSON array")
    if any(not isinstance(value, str) or not _REPOSITORY.fullmatch(value) for value in values):
        raise ValidationSchedulerRuntimeConfigurationError("repository allowlist contains an invalid owner/repository")
    if len(values) != len(set(values)):
        raise ValidationSchedulerRuntimeConfigurationError("repository allowlist contains duplicates")
    return set(values)


def _worker_ids(raw: str) -> dict[str, str]:
    values = _json_object(raw, _WORKERS)
    result: dict[str, str] = {}
    for key_id, worker_id in values.items():
        if not _SHA256.fullmatch(key_id) or not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
            raise ValidationSchedulerRuntimeConfigurationError("trusted worker key-ID mapping is invalid")
        if worker_id in result.values():
            raise ValidationSchedulerRuntimeConfigurationError("worker identities must be unique")
        result[key_id] = worker_id
    return result


class TenantScopedValidationDispatchPublisher:
    """Create a tenant-scoped PostgreSQL queue adapter for each dispatch."""

    def __init__(
        self, *, ledger: PostgresValidationDispatchLedger, dsn: str,
        connect_factory=None,
    ) -> None:
        self.ledger = ledger
        self.dsn = dsn
        self.connect_factory = connect_factory

    def publish_prepared(self, *, tenant_id: str, principal_id: str, dispatch):
        queue = PostgresValidationQueue(
            self.dsn, tenant_id=tenant_id, principal_id=principal_id,
            connect_factory=self.connect_factory,
        )
        publisher = ValidationDispatchPublisher(ledger=self.ledger, queue=queue)
        return publisher.publish_prepared(
            tenant_id=tenant_id, principal_id=principal_id, dispatch=dispatch
        )

    def reap_expired_leases(self, *, tenant_id: str, principal_id: str, limit: int = 50):
        queue = PostgresValidationQueue(
            self.dsn, tenant_id=tenant_id, principal_id=principal_id,
            connect_factory=self.connect_factory,
        )
        return queue.reap_expired_leases(limit=limit)


def build_validation_scheduler_from_env(environ: Mapping[str, str] | None = None):
    """Build the isolated scheduler only when all operator settings are explicit.

    The scheduler DSN must connect as the non-owner
    omnis_validation_scheduler role. Its service principal must be active in
    each tenant it dispatches for. Never place the private key or DSN in the
    FastAPI/API environment or inside a validation worker.
    """
    env = os.environ if environ is None else environ
    enabled = env.get(_ENABLED, "").strip().lower()
    present = [name for name in _REQUIRED if env.get(name)]
    if enabled not in {"", "true", "false"}:
        raise ValidationSchedulerRuntimeConfigurationError(f"{_ENABLED} must be true or false")
    if enabled != "true":
        if present:
            state = "explicitly disabled" if enabled == "false" else "missing its enable flag"
            raise ValidationSchedulerRuntimeConfigurationError(
                f"scheduler settings are present while the scheduler is {state}"
            )
        return None

    missing = [name for name in _REQUIRED if not env.get(name, "").strip()]
    if missing:
        raise ValidationSchedulerRuntimeConfigurationError(
            "scheduler is enabled but required settings are missing: " + ", ".join(missing)
        )
    dsn = env[_DSN].strip()
    if not dsn.startswith(("postgresql://", "postgres://")):
        raise ValidationSchedulerRuntimeConfigurationError(
            f"{_DSN} must be a dedicated PostgreSQL DSN"
        )
    principal = env[_PRINCIPAL].strip()
    try:
        normalized = str(UUID(principal))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValidationSchedulerRuntimeConfigurationError(
            f"{_PRINCIPAL} must be a canonical UUID"
        ) from exc
    if normalized != principal:
        raise ValidationSchedulerRuntimeConfigurationError(
            f"{_PRINCIPAL} must be a canonical UUID"
        )

    private_key = _private_key(env[_PRIVATE_KEY].strip())
    profiles = _profiles(env[_PROFILES])
    repositories = _repositories(env[_REPOSITORIES])
    worker_ids = _worker_ids(env[_WORKERS])

    nonce_registry = PostgresValidationNonceRegistry(dsn)
    ledger = PostgresValidationDispatchLedger(dsn)
    issuer = ValidationDispatchIssuer(
        scheduler_private_key=private_key,
        nonce_registry=nonce_registry,
        allowed_profiles=profiles,
        allowed_repositories=repositories,
        trusted_worker_ids=worker_ids,
        nonce_principal_id=principal,
    )
    publisher = TenantScopedValidationDispatchPublisher(ledger=ledger, dsn=dsn)
    return ValidationDispatchOrchestrator(issuer=issuer, ledger=ledger, publisher=publisher)


def build_validation_scheduler_service_from_env(environ: Mapping[str, str] | None = None):
    """Build the complete proposal-to-artifact scheduler service.

    In addition to the core scheduler settings, this requires a private
    shared-volume artifact root. A short-lived GitHub App installation token is
    optional for public repositories and required by GitHub for private ones.
    The queue consumer must mount the same artifact volume; workers never do.
    """
    env = os.environ if environ is None else environ
    orchestrator = build_validation_scheduler_from_env(env)
    if orchestrator is None:
        return None
    artifact_root = env.get("OMNIS_VALIDATION_ARTIFACT_ROOT", "").strip()
    if not artifact_root:
        raise ValidationSchedulerRuntimeConfigurationError(
            "OMNIS_VALIDATION_ARTIFACT_ROOT is required for the complete scheduler service"
        )
    token = env.get("OMNIS_VALIDATION_GITHUB_TOKEN")
    provider = GitHubArchiveProvider(token=token)
    intake = ValidationRepositorySnapshotIntake(
        provider=provider,
        allowed_repositories=set(orchestrator.issuer.allowed_repositories),
    )
    artifacts = FilesystemValidationArtifactStore(artifact_root)
    jobs = EngineeringJobStore(orchestrator.ledger.dsn)
    return ValidationSchedulerService(
        job_store=jobs,
        repository_intake=intake,
        artifact_store=artifacts,
        orchestrator=orchestrator,
    )


def build_validation_queue_consumer_from_env(
    transport: ValidationWorkerTransport,
    environ: Mapping[str, str] | None = None,
):
    """Build one tenant/worker queue consumer in a separate trusted process.

    The consumer uses its own non-owner database role and service principal.
    The transport is injected so production can require a pinned mTLS worker
    endpoint; this builder never silently substitutes an in-process runner.
    """
    env = os.environ if environ is None else environ
    enabled = env.get("OMNIS_VALIDATION_CONSUMER_ENABLED", "false").strip().lower()
    if enabled != "true":
        return None
    required = (
        "OMNIS_VALIDATION_CONSUMER_DATABASE_URL",
        "OMNIS_VALIDATION_CONSUMER_TENANT_ID",
        "OMNIS_VALIDATION_CONSUMER_PRINCIPAL_ID",
        "OMNIS_VALIDATION_CONSUMER_ID",
        "OMNIS_VALIDATION_CONSUMER_WORKER_ID",
        "OMNIS_VALIDATION_ARTIFACT_ROOT",
    )
    missing = [key for key in required if not env.get(key, "").strip()]
    if missing:
        raise ValidationSchedulerRuntimeConfigurationError(
            "queue consumer configuration is incomplete: " + ", ".join(missing)
        )
    worker_id = env["OMNIS_VALIDATION_CONSUMER_WORKER_ID"].strip()
    if getattr(transport, "worker_id", None) != worker_id:
        raise ValidationSchedulerRuntimeConfigurationError(
            "authenticated transport worker identity does not match consumer configuration"
        )
    try:
        lease_seconds = int(env.get("OMNIS_VALIDATION_CONSUMER_LEASE_SECONDS", "120"))
        renew_interval = int(env.get("OMNIS_VALIDATION_CONSUMER_RENEW_INTERVAL_SECONDS", "30"))
        max_deliveries = int(env.get("OMNIS_VALIDATION_CONSUMER_MAX_DELIVERIES", "3"))
        retry_delay = int(env.get("OMNIS_VALIDATION_CONSUMER_RETRY_DELAY_SECONDS", "15"))
    except (TypeError, ValueError) as exc:
        raise ValidationSchedulerRuntimeConfigurationError(
            "queue consumer numeric settings must be integers"
        ) from exc
    dsn = env["OMNIS_VALIDATION_CONSUMER_DATABASE_URL"].strip()
    tenant_id = env["OMNIS_VALIDATION_CONSUMER_TENANT_ID"].strip()
    principal_id = env["OMNIS_VALIDATION_CONSUMER_PRINCIPAL_ID"].strip()
    queue = PostgresValidationQueue(
        dsn, tenant_id=tenant_id, principal_id=principal_id
    )
    ledger = PostgresValidationDispatchLedger(dsn)
    artifacts = FilesystemValidationArtifactStore(
        env["OMNIS_VALIDATION_ARTIFACT_ROOT"].strip()
    )
    return ValidationQueueConsumer(
        queue=queue,
        ledger=ledger,
        artifact_store=artifacts,
        transport=transport,
        tenant_id=tenant_id,
        principal_id=principal_id,
        consumer_id=env["OMNIS_VALIDATION_CONSUMER_ID"].strip(),
        lease_seconds=lease_seconds,
        renew_interval_seconds=renew_interval,
        max_deliveries=max_deliveries,
        retry_delay_seconds=retry_delay,
    )
