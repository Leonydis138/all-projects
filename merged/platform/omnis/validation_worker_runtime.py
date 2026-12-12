"""Fail-closed opt-in wiring for the remote validation worker claim API.

The worker control-plane DSN is deliberately separate from OMNIS_DATABASE_URL.
The endpoint is mounted only when every deployment prerequisite is explicit.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import hashlib
import re
from typing import Mapping
from uuid import UUID

from .postgres_validation_dispatch import PostgresValidationDispatchLedger
from .postgres_validation_dispatch_claim import PostgresValidationDispatchAttemptClaimLedger
from .validation_dispatch_claim import ValidationDispatchClaimService
from .validation_worker_credentials import (
    WorkerCredentialVerifier,
    PostgresWorkerCredentialReplayGuard,
    WORKER_RESULT_CREDENTIAL_AUDIENCE,
    create_worker_claim_router,
)
from .postgres_audit import PostgresAuditLog
from .postgres_validation_evidence import PostgresValidationEvidenceCollector
from .validation_result_transport import create_worker_result_router

_ENABLED = "OMNIS_VALIDATION_WORKER_CLAIM_ENABLED"
_TLS_ACK = "OMNIS_VALIDATION_WORKER_HTTPS_TERMINATION_CONFIRMED"
_DSN = "OMNIS_VALIDATION_DISPATCH_DATABASE_URL"
_PRINCIPAL = "OMNIS_VALIDATION_DISPATCH_PRINCIPAL_ID"
_PUBLIC_KEYS = "OMNIS_VALIDATION_WORKER_PUBLIC_KEYS_JSON"
_WORKER_IDS = "OMNIS_VALIDATION_WORKER_IDS_JSON"
_REQUIRED = (_TLS_ACK, _DSN, _PRINCIPAL, _PUBLIC_KEYS, _WORKER_IDS)


class WorkerClaimRuntimeConfigurationError(ValueError):
    """The worker claim endpoint was enabled with incomplete or unsafe config."""


def _require_dedicated_postgres_login(dsn: str, setting: str, username: str) -> None:
    from urllib.parse import urlsplit

    try:
        parsed = urlsplit(dsn)
    except ValueError as exc:
        raise WorkerClaimRuntimeConfigurationError(
            f"{setting} must be a valid PostgreSQL DSN"
        ) from exc
    if (
        parsed.scheme not in {"postgresql", "postgres"}
        or parsed.username != username
        or not parsed.hostname
        or not parsed.path.strip("/")
    ):
        raise WorkerClaimRuntimeConfigurationError(
            f"{setting} must be a PostgreSQL DSN using the dedicated {username} LOGIN role"
        )


def _json_object(raw: str, name: str) -> dict[str, object]:
    def unique_object(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f"duplicate key: {key}")
            value[key] = item
        return value

    try:
        value = json.loads(raw, object_pairs_hook=unique_object)
    except (TypeError, ValueError) as exc:
        raise WorkerClaimRuntimeConfigurationError(
            f"{name} must be valid JSON without duplicate keys"
        ) from exc
    if not isinstance(value, dict) or not value:
        raise WorkerClaimRuntimeConfigurationError(f"{name} must be a non-empty JSON object")
    if any(not isinstance(key, str) or not key for key in value):
        raise WorkerClaimRuntimeConfigurationError(f"{name} contains an invalid key")
    return value


def _public_keyring(raw: str) -> dict[str, bytes]:
    values = _json_object(raw, _PUBLIC_KEYS)
    result: dict[str, bytes] = {}
    for key_id, encoded in values.items():
        if not isinstance(encoded, str) or not encoded or len(encoded) > 128:
            raise WorkerClaimRuntimeConfigurationError("worker public key encoding is invalid")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", encoded):
            raise WorkerClaimRuntimeConfigurationError("worker public key encoding is invalid")
        try:
            padded = encoded + "=" * (-len(encoded) % 4)
            key = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
        except (ValueError, UnicodeError, binascii.Error) as exc:
            raise WorkerClaimRuntimeConfigurationError("worker public key encoding is invalid") from exc
        canonical = base64.urlsafe_b64encode(key).decode("ascii").rstrip("=")
        if canonical != encoded:
            raise WorkerClaimRuntimeConfigurationError("worker public key encoding is not canonical")
        if len(key) != 32:
            raise WorkerClaimRuntimeConfigurationError("Ed25519 worker public keys must be 32 bytes")
        if hashlib.sha256(key).hexdigest() != key_id:
            raise WorkerClaimRuntimeConfigurationError("worker public key does not match its key ID")
        result[key_id] = key
    return result


def build_worker_claim_router_from_env(environ: Mapping[str, str] | None = None):
    """Return the claim router only for a fully configured, explicit deployment.

    HTTPS termination confirmation is an operator assertion: the ingress must
    terminate TLS and forward requests to this ASGI app over a trusted channel.
    This function never falls back to the general OMNIS application DSN.
    """
    env = os.environ if environ is None else environ
    enabled = env.get(_ENABLED, "").strip().lower()
    present = [name for name in _REQUIRED if env.get(name)]
    if enabled not in {"", "true", "false"}:
        raise WorkerClaimRuntimeConfigurationError(f"{_ENABLED} must be true or false")
    if enabled != "true":
        if present:
            state = "explicitly disabled" if enabled == "false" else "missing its enable flag"
            raise WorkerClaimRuntimeConfigurationError(
                f"worker claim settings are present while the endpoint is {state}"
            )
        return None

    missing = [name for name in _REQUIRED if not env.get(name, "").strip()]
    if missing:
        raise WorkerClaimRuntimeConfigurationError(
            "worker claim endpoint is enabled but required settings are missing: "
            + ", ".join(missing)
        )
    if env[_TLS_ACK].strip().lower() != "true":
        raise WorkerClaimRuntimeConfigurationError(
            f"{_TLS_ACK} must be true before mounting the bearer-token endpoint"
        )

    dsn = env[_DSN].strip()
    _require_dedicated_postgres_login(
        dsn, _DSN, "omnis_validation_dispatch_claim_login"
    )
    principal = env[_PRINCIPAL].strip()
    try:
        normalized = str(UUID(principal))
    except (ValueError, TypeError, AttributeError) as exc:
        raise WorkerClaimRuntimeConfigurationError(
            f"{_PRINCIPAL} must be a canonical UUID"
        ) from exc
    if normalized != principal:
        raise WorkerClaimRuntimeConfigurationError(
            f"{_PRINCIPAL} must be a canonical UUID"
        )

    public_keys = _public_keyring(env[_PUBLIC_KEYS])
    worker_ids_raw = _json_object(env[_WORKER_IDS], _WORKER_IDS)
    worker_ids: dict[str, str] = {}
    for key_id, worker_id in worker_ids_raw.items():
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise WorkerClaimRuntimeConfigurationError("worker identity mapping is invalid")
        worker_ids[key_id] = worker_id
    if set(public_keys) != set(worker_ids):
        raise WorkerClaimRuntimeConfigurationError(
            "worker public-key and key-ID-to-worker mappings must contain identical key IDs"
        )

    ledger = PostgresValidationDispatchLedger(dsn)
    service = ValidationDispatchClaimService(
        ledger=ledger,
        control_plane_principal_id=principal,
    )
    verifier = WorkerCredentialVerifier(
        trusted_public_keys=public_keys,
        trusted_worker_ids=worker_ids,
        replay_guard=PostgresWorkerCredentialReplayGuard(dsn=dsn),
    )
    return create_worker_claim_router(service=service, verifier=verifier, require_https=True)



_CIRCLECI_CLAIM_ENABLED = "OMNIS_CIRCLECI_WORKER_CLAIM_ENABLED"
_CIRCLECI_CLAIM_TLS_ACK = "OMNIS_CIRCLECI_WORKER_CLAIM_HTTPS_TERMINATION_CONFIRMED"
_CIRCLECI_CLAIM_DSN = "OMNIS_CIRCLECI_WORKER_CLAIM_DATABASE_URL"
_CIRCLECI_CLAIM_PUBLIC_KEYS = "OMNIS_CIRCLECI_WORKER_PUBLIC_KEYS_JSON"
_CIRCLECI_CLAIM_WORKER_IDS = "OMNIS_CIRCLECI_WORKER_IDS_JSON"


def build_circleci_worker_claim_router_from_env(environ: Mapping[str, str] | None = None):
    """Build the attempt-only CircleCI claim route with a function-only DB role."""
    from urllib.parse import urlsplit

    env = os.environ if environ is None else environ
    enabled = env.get(_CIRCLECI_CLAIM_ENABLED, "").strip().lower()
    required = (
        _CIRCLECI_CLAIM_TLS_ACK, _CIRCLECI_CLAIM_DSN,
        _CIRCLECI_CLAIM_PUBLIC_KEYS, _CIRCLECI_CLAIM_WORKER_IDS,
    )
    present = [name for name in required if env.get(name)]
    if enabled not in {"", "true", "false"}:
        raise WorkerClaimRuntimeConfigurationError(
            f"{_CIRCLECI_CLAIM_ENABLED} must be true or false"
        )
    if enabled != "true":
        if present:
            state = "explicitly disabled" if enabled == "false" else "missing its enable flag"
            raise WorkerClaimRuntimeConfigurationError(
                f"CircleCI worker claim settings are present while the route is {state}"
            )
        return None
    missing = [name for name in required if not env.get(name, "").strip()]
    if missing:
        raise WorkerClaimRuntimeConfigurationError(
            "CircleCI worker claim route is enabled but settings are missing: " + ", ".join(missing)
        )
    if env[_CIRCLECI_CLAIM_TLS_ACK].strip().lower() != "true":
        raise WorkerClaimRuntimeConfigurationError(
            f"{_CIRCLECI_CLAIM_TLS_ACK} must be true before mounting the bearer-token endpoint"
        )
    dsn = env[_CIRCLECI_CLAIM_DSN].strip()
    try:
        parsed = urlsplit(dsn)
    except ValueError as exc:
        raise WorkerClaimRuntimeConfigurationError(
            f"{_CIRCLECI_CLAIM_DSN} must be a valid PostgreSQL URL"
        ) from exc
    if (
        parsed.scheme not in {"postgresql", "postgres"}
        or parsed.username != "omnis_validation_worker_claim_login"
        or not parsed.hostname
        or not parsed.path.strip("/")
    ):
        raise WorkerClaimRuntimeConfigurationError(
            f"{_CIRCLECI_CLAIM_DSN} must use the dedicated omnis_validation_worker_claim_login role"
        )

    public_keys = _public_keyring(env[_CIRCLECI_CLAIM_PUBLIC_KEYS])
    worker_ids_raw = _json_object(env[_CIRCLECI_CLAIM_WORKER_IDS], _CIRCLECI_CLAIM_WORKER_IDS)
    worker_ids = {
        key: value for key, value in worker_ids_raw.items()
        if isinstance(value, str) and value.strip()
    }
    if set(public_keys) != set(worker_ids) or len(worker_ids) != len(worker_ids_raw):
        raise WorkerClaimRuntimeConfigurationError(
            "CircleCI worker public-key and identity mappings must match exactly"
        )

    ledger = PostgresValidationDispatchAttemptClaimLedger(dsn)
    service = ValidationDispatchClaimService(ledger=ledger)
    verifier = WorkerCredentialVerifier(
        trusted_public_keys=public_keys,
        trusted_worker_ids=worker_ids,
        replay_guard=PostgresWorkerCredentialReplayGuard(dsn=dsn),
    )
    return create_worker_claim_router(
        service=service,
        verifier=verifier,
        require_https=True,
        route_path="/internal/validation/circleci/dispatch/claim",
    )


_RESULT_ENABLED = "OMNIS_VALIDATION_RESULT_SUBMIT_ENABLED"
_RESULT_TLS_ACK = "OMNIS_VALIDATION_RESULT_SUBMIT_HTTPS_TERMINATION_CONFIRMED"
_RESULT_DSN = "OMNIS_VALIDATION_RESULT_DATABASE_URL"
_RESULT_PRINCIPAL = "OMNIS_VALIDATION_RESULT_COLLECTOR_PRINCIPAL_ID"
_RESULT_CREDENTIAL_KEYS = "OMNIS_VALIDATION_RESULT_CREDENTIAL_PUBLIC_KEYS_JSON"
_RESULT_CREDENTIAL_WORKERS = "OMNIS_VALIDATION_RESULT_CREDENTIAL_WORKER_IDS_JSON"
_RESULT_WORKER_KEYS = "OMNIS_VALIDATION_RESULT_WORKER_PUBLIC_KEYS_JSON"
_RESULT_SCHEDULER_KEYS = "OMNIS_VALIDATION_RESULT_SCHEDULER_PUBLIC_KEYS_JSON"
_RESULT_WORKERS = "OMNIS_VALIDATION_RESULT_WORKER_IDS_JSON"
_RESULT_PROFILES = "OMNIS_VALIDATION_RESULT_ALLOWED_PROFILES_JSON"


def build_worker_result_router_from_env(environ: Mapping[str, str] | None = None):
    """Build result ingress only with a complete, isolated collector configuration."""
    env = os.environ if environ is None else environ
    enabled = env.get(_RESULT_ENABLED, "").strip().lower()
    required = (
        _RESULT_TLS_ACK, _RESULT_DSN, _RESULT_PRINCIPAL, _RESULT_CREDENTIAL_KEYS,
        _RESULT_CREDENTIAL_WORKERS, _RESULT_WORKER_KEYS, _RESULT_SCHEDULER_KEYS,
        _RESULT_WORKERS, _RESULT_PROFILES,
    )
    present = [name for name in required if env.get(name)]
    if enabled not in {"", "true", "false"}:
        raise WorkerClaimRuntimeConfigurationError(f"{_RESULT_ENABLED} must be true or false")
    if enabled != "true":
        if present:
            state = "explicitly disabled" if enabled == "false" else "missing its enable flag"
            raise WorkerClaimRuntimeConfigurationError(
                f"worker result settings are present while result ingress is {state}"
            )
        return None
    missing = [name for name in required if not env.get(name, "").strip()]
    if missing:
        raise WorkerClaimRuntimeConfigurationError(
            "worker result ingress is enabled but required settings are missing: " + ", ".join(missing)
        )
    if env[_RESULT_TLS_ACK].strip().lower() != "true":
        raise WorkerClaimRuntimeConfigurationError(
            f"{_RESULT_TLS_ACK} must be true before mounting result ingress"
        )
    dsn = env[_RESULT_DSN].strip()
    _require_dedicated_postgres_login(
        dsn, _RESULT_DSN, "omnis_validation_collector_login"
    )
    principal = env[_RESULT_PRINCIPAL].strip()
    try:
        if str(UUID(principal)) != principal:
            raise ValueError("non-canonical UUID")
    except (ValueError, TypeError, AttributeError) as exc:
        raise WorkerClaimRuntimeConfigurationError(
            f"{_RESULT_PRINCIPAL} must be a canonical UUID"
        ) from exc

    credential_keys = _public_keyring(env[_RESULT_CREDENTIAL_KEYS])
    credential_workers_raw = _json_object(env[_RESULT_CREDENTIAL_WORKERS], _RESULT_CREDENTIAL_WORKERS)
    credential_workers = {key: value for key, value in credential_workers_raw.items()
                          if isinstance(value, str) and value.strip()}
    if set(credential_keys) != set(credential_workers) or len(credential_workers) != len(credential_workers_raw):
        raise WorkerClaimRuntimeConfigurationError("result credential key and worker mappings must match exactly")

    worker_keys = _public_keyring(env[_RESULT_WORKER_KEYS])
    scheduler_keys = _public_keyring(env[_RESULT_SCHEDULER_KEYS])
    worker_ids_raw = _json_object(env[_RESULT_WORKERS], _RESULT_WORKERS)
    worker_ids = {key: value for key, value in worker_ids_raw.items()
                  if isinstance(value, str) and value.strip()}
    if set(worker_keys) != set(worker_ids) or len(worker_ids) != len(worker_ids_raw):
        raise WorkerClaimRuntimeConfigurationError("result signing key and worker mappings must match exactly")
    profiles_raw = _json_object(env[_RESULT_PROFILES], _RESULT_PROFILES)
    profiles = {}
    for profile_id, profile in profiles_raw.items():
        if not isinstance(profile, dict) or set(profile) != {
            "profile_version", "image_digest", "command_sha256"
        }:
            raise WorkerClaimRuntimeConfigurationError("result execution profile registry is malformed")
        profiles[profile_id] = profile

    verifier = WorkerCredentialVerifier(
        trusted_public_keys=credential_keys,
        trusted_worker_ids=credential_workers,
        audience=WORKER_RESULT_CREDENTIAL_AUDIENCE,
    )
    collector = PostgresValidationEvidenceCollector(
        dsn,
        trusted_scheduler_keys=scheduler_keys,
        trusted_worker_keys=worker_keys,
        trusted_worker_ids=worker_ids,
        allowed_profiles=profiles,
        expected_audience=worker_ids,
        collector_principal_id=principal,
    )
    audit_log = PostgresAuditLog(dsn, actor="omnis-validation-result-collector")
    return create_worker_result_router(
        collector=collector, audit_log=audit_log, verifier=verifier, require_https=True
    )
