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
from .validation_dispatch_claim import ValidationDispatchClaimService
from .validation_worker_credentials import (
    WorkerCredentialVerifier,
    WORKER_RESULT_CREDENTIAL_AUDIENCE,
    create_worker_claim_router,
)
from .postgres_audit import PostgresAuditLog
from .postgres_validation_evidence import PostgresValidationEvidenceCollector
from .validation_result_transport import create_worker_result_router
from .signed_validation_worker import SignedValidationWorker, command_vector_sha256
from .validation_worker import DockerValidationRunner, ValidationLimits, ValidationPolicy
from .validation_worker_http_clients import (
    HTTPValidationDispatchClaimClient,
    HTTPValidationResultSubmitter,
    RotatingFileCredentialProvider,
)
from .validation_worker_service import (
    ASGIMTLSClientCertificateVerifier,
    ValidationWorkerExecutionService,
    create_validation_worker_execution_router,
)
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

_ENABLED = "OMNIS_VALIDATION_WORKER_CLAIM_ENABLED"
_TLS_ACK = "OMNIS_VALIDATION_WORKER_HTTPS_TERMINATION_CONFIRMED"
_DSN = "OMNIS_VALIDATION_DISPATCH_DATABASE_URL"
_PRINCIPAL = "OMNIS_VALIDATION_DISPATCH_PRINCIPAL_ID"
_PUBLIC_KEYS = "OMNIS_VALIDATION_WORKER_PUBLIC_KEYS_JSON"
_WORKER_IDS = "OMNIS_VALIDATION_WORKER_IDS_JSON"
_REQUIRED = (_TLS_ACK, _DSN, _PRINCIPAL, _PUBLIC_KEYS, _WORKER_IDS)


class WorkerClaimRuntimeConfigurationError(ValueError):
    """The worker claim endpoint was enabled with incomplete or unsafe config."""


def _json_object(raw: str, name: str) -> dict[str, object]:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise WorkerClaimRuntimeConfigurationError(f"{name} must be valid JSON") from exc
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
    if not dsn.startswith(("postgresql://", "postgres://")):
        raise WorkerClaimRuntimeConfigurationError(
            f"{_DSN} must be a PostgreSQL DSN dedicated to the dispatch control plane"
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
    )
    return create_worker_claim_router(service=service, verifier=verifier, require_https=True)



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
    if not dsn.startswith(("postgresql://", "postgres://")):
        raise WorkerClaimRuntimeConfigurationError(
            f"{_RESULT_DSN} must be a dedicated PostgreSQL collector DSN"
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


_REMOTE_EXECUTION_ENABLED = "OMNIS_REMOTE_WORKER_EXECUTION_ENABLED"
_REMOTE_TLS_ACK = "OMNIS_REMOTE_WORKER_MTLS_SERVER_CONFIRMED"
_REMOTE_REQUIRED = (
    _REMOTE_TLS_ACK,
    "OMNIS_REMOTE_WORKER_ID",
    "OMNIS_REMOTE_WORKER_PRIVATE_KEY_B64",
    "OMNIS_REMOTE_WORKER_SCHEDULER_PUBLIC_KEYS_JSON",
    "OMNIS_REMOTE_WORKER_POLICIES_JSON",
    "OMNIS_REMOTE_WORKER_CONTROL_PLANE_CERT_FINGERPRINTS_JSON",
    "OMNIS_REMOTE_WORKER_TEMP_ROOT",
    "OMNIS_REMOTE_WORKER_CLAIM_ENDPOINT",
    "OMNIS_REMOTE_WORKER_CLAIM_CREDENTIAL_FILE",
    "OMNIS_REMOTE_WORKER_RESULT_ENDPOINT",
    "OMNIS_REMOTE_WORKER_RESULT_CREDENTIAL_FILE",
    "OMNIS_REMOTE_WORKER_CA_BUNDLE",
    "OMNIS_REMOTE_WORKER_CLIENT_CERTIFICATE",
    "OMNIS_REMOTE_WORKER_CLIENT_PRIVATE_KEY",
)


def _worker_private_key(raw: str) -> Ed25519PrivateKey:
    if not isinstance(raw, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", raw):
        raise WorkerClaimRuntimeConfigurationError(
            "remote worker private key must be canonical base64url Ed25519 key material"
        )
    try:
        padded = raw + "=" * (-len(raw) % 4)
        decoded = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise WorkerClaimRuntimeConfigurationError("remote worker private key is malformed") from exc
    canonical = base64.urlsafe_b64encode(decoded).decode("ascii").rstrip("=")
    if canonical != raw or len(decoded) != 32:
        raise WorkerClaimRuntimeConfigurationError("remote worker private key must decode to 32 bytes")
    return Ed25519PrivateKey.from_private_bytes(decoded)


def build_remote_worker_execution_router_from_env(
    environ: Mapping[str, str] | None = None,
):
    """Build one remote worker endpoint only with explicit mTLS and execution policy.

    The ASGI server must require client certificates and expose the verified
    leaf certificate through the ASGI TLS extension. Outbound claim/result
    credentials are read from mounted files on every request so a secret
    provisioner can rotate short-lived bearer credentials without code changes.
    """
    env = os.environ if environ is None else environ
    enabled = env.get(_REMOTE_EXECUTION_ENABLED, "").strip().lower()
    present = [name for name in _REMOTE_REQUIRED if env.get(name)]
    if enabled not in {"", "true", "false"}:
        raise WorkerClaimRuntimeConfigurationError(
            f"{_REMOTE_EXECUTION_ENABLED} must be true or false"
        )
    if enabled != "true":
        if present:
            state = "explicitly disabled" if enabled == "false" else "missing its enable flag"
            raise WorkerClaimRuntimeConfigurationError(
                f"remote worker settings are present while execution is {state}"
            )
        return None
    missing = [name for name in _REMOTE_REQUIRED if not env.get(name, "").strip()]
    if missing:
        raise WorkerClaimRuntimeConfigurationError(
            "remote worker execution is enabled but settings are missing: " + ", ".join(missing)
        )
    if env[_REMOTE_TLS_ACK].strip().lower() != "true":
        raise WorkerClaimRuntimeConfigurationError(
            f"{_REMOTE_TLS_ACK} must be true before mounting the mTLS worker endpoint"
        )

    worker_id = env["OMNIS_REMOTE_WORKER_ID"].strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", worker_id):
        raise WorkerClaimRuntimeConfigurationError("remote worker identity is invalid")
    scheduler_keys = _public_keyring(env["OMNIS_REMOTE_WORKER_SCHEDULER_PUBLIC_KEYS_JSON"])
    private_key = _worker_private_key(env["OMNIS_REMOTE_WORKER_PRIVATE_KEY_B64"].strip())

    policies_raw = _json_object(
        env["OMNIS_REMOTE_WORKER_POLICIES_JSON"], "OMNIS_REMOTE_WORKER_POLICIES_JSON"
    )
    policies: dict[str, ValidationPolicy] = {}
    allowed_profiles: dict[str, dict[str, str]] = {}
    for profile_id, value in policies_raw.items():
        if not isinstance(value, dict) or set(value) != {
            "profile_version", "image", "commands"
        }:
            raise WorkerClaimRuntimeConfigurationError("remote worker policy entry is malformed")
        if (
            not isinstance(value["profile_version"], str) or not value["profile_version"]
            or not isinstance(value["image"], str)
            or not isinstance(value["commands"], list) or not value["commands"]
            or any(
                not isinstance(command, list) or not command
                or any(not isinstance(argument, str) or not argument for argument in command)
                for command in value["commands"]
            )
        ):
            raise WorkerClaimRuntimeConfigurationError("remote worker policy fields are invalid")
        try:
            commands = tuple(tuple(command) for command in value["commands"])
            policy = ValidationPolicy(
                policy_id=profile_id,
                image=value["image"],
                commands=commands,
            )
        except (TypeError, ValueError) as exc:
            raise WorkerClaimRuntimeConfigurationError("remote worker validation policy is invalid") from exc
        image_digest = policy.image.rsplit("@", 1)[1]
        policies[profile_id] = policy
        allowed_profiles[profile_id] = {
            "profile_version": value["profile_version"],
            "image_digest": image_digest,
            "command_sha256": command_vector_sha256(policy),
        }

    fingerprints = _json_object(
        env["OMNIS_REMOTE_WORKER_CONTROL_PLANE_CERT_FINGERPRINTS_JSON"],
        "OMNIS_REMOTE_WORKER_CONTROL_PLANE_CERT_FINGERPRINTS_JSON",
    )
    try:
        identity_verifier = ASGIMTLSClientCertificateVerifier(fingerprints)
        limits = ValidationLimits(
            timeout_seconds=int(env.get("OMNIS_REMOTE_WORKER_TIMEOUT_SECONDS", "300")),
            memory=env.get("OMNIS_REMOTE_WORKER_MEMORY", "1g"),
            cpus=float(env.get("OMNIS_REMOTE_WORKER_CPUS", "1.0")),
            pids=int(env.get("OMNIS_REMOTE_WORKER_PIDS", "128")),
            workspace_bytes=int(env.get("OMNIS_REMOTE_WORKER_WORKSPACE_BYTES", str(128 * 1024 * 1024))),
            output_bytes=int(env.get("OMNIS_REMOTE_WORKER_OUTPUT_BYTES", str(1024 * 1024))),
        )
        runner = DockerValidationRunner(
            limits=limits,
            docker_binary=env.get("OMNIS_REMOTE_WORKER_DOCKER_BINARY", "docker"),
            create_timeout_seconds=int(env.get("OMNIS_REMOTE_WORKER_CREATE_TIMEOUT_SECONDS", "20")),
        )
        http_timeout = int(env.get("OMNIS_REMOTE_WORKER_HTTP_TIMEOUT_SECONDS", "30"))
        claim_client = HTTPValidationDispatchClaimClient(
            endpoint=env["OMNIS_REMOTE_WORKER_CLAIM_ENDPOINT"].strip(),
            credential_provider=RotatingFileCredentialProvider(
                env["OMNIS_REMOTE_WORKER_CLAIM_CREDENTIAL_FILE"].strip()
            ),
            ca_bundle=env["OMNIS_REMOTE_WORKER_CA_BUNDLE"].strip(),
            client_certificate=env["OMNIS_REMOTE_WORKER_CLIENT_CERTIFICATE"].strip(),
            client_private_key=env["OMNIS_REMOTE_WORKER_CLIENT_PRIVATE_KEY"].strip(),
            timeout_seconds=http_timeout,
        )
        result_submitter = HTTPValidationResultSubmitter(
            endpoint=env["OMNIS_REMOTE_WORKER_RESULT_ENDPOINT"].strip(),
            credential_provider=RotatingFileCredentialProvider(
                env["OMNIS_REMOTE_WORKER_RESULT_CREDENTIAL_FILE"].strip()
            ),
            ca_bundle=env["OMNIS_REMOTE_WORKER_CA_BUNDLE"].strip(),
            client_certificate=env["OMNIS_REMOTE_WORKER_CLIENT_CERTIFICATE"].strip(),
            client_private_key=env["OMNIS_REMOTE_WORKER_CLIENT_PRIVATE_KEY"].strip(),
            timeout_seconds=http_timeout,
        )
        worker = SignedValidationWorker(
            runner=runner,
            worker_id=worker_id,
            worker_private_key=private_key,
            trusted_scheduler_keys=scheduler_keys,
            expected_audience=worker_id,
            allowed_profiles=allowed_profiles,
        )
        service = ValidationWorkerExecutionService(
            worker=worker,
            claim_client=claim_client,
            result_submitter=result_submitter,
            policies=policies,
            identity_verifier=identity_verifier,
            allowed_control_plane_identities=set(fingerprints.values()),
            temp_root=env["OMNIS_REMOTE_WORKER_TEMP_ROOT"].strip(),
        )
        router = create_validation_worker_execution_router(service, require_https=True)
        router.add_event_handler("shutdown", claim_client.close)
        router.add_event_handler("shutdown", result_submitter.close)
        return router
    except WorkerClaimRuntimeConfigurationError:
        raise
    except Exception as exc:
        raise WorkerClaimRuntimeConfigurationError(
            "remote worker runtime configuration is invalid"
        ) from exc
