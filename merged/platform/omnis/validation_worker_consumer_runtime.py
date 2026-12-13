"""Fail-closed environment builder and process entry point for OMNIS consumers."""
from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import re
import signal
import threading
import time
from typing import Mapping
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .postgres_validation_queue import PostgresValidationQueue
from .signed_validation_worker import SignedValidationWorker, command_vector_sha256
from .validation_remote_artifacts import RemoteValidationArtifactStore
from .validation_queue_consumer import ValidationQueueConsumer
from .validation_worker import (
    DockerValidationRunner,
    ValidationLimits,
    ValidationPolicy,
    ValidationWorkerError,
)
from .validation_worker_credentials import (
    WORKER_CREDENTIAL_AUDIENCE,
    WORKER_RESULT_CREDENTIAL_AUDIENCE,
    WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    issue_worker_credential,
)
from .validation_worker_https import WorkerHTTPSControlPlaneClient

_ENABLED = "OMNIS_VALIDATION_CONSUMER_ENABLED"
_DSN = "OMNIS_VALIDATION_CONSUMER_DATABASE_URL"
_TENANT = "OMNIS_VALIDATION_CONSUMER_TENANT_ID"
_PRINCIPAL = "OMNIS_VALIDATION_CONSUMER_PRINCIPAL_ID"
_WORKER = "OMNIS_VALIDATION_CONSUMER_WORKER_ID"
_CONSUMER = "OMNIS_VALIDATION_CONSUMER_ID"
_ARTIFACTS = "OMNIS_VALIDATION_CONSUMER_ARTIFACT_ROOT"
_CLAIM_URL = "OMNIS_VALIDATION_CONSUMER_CLAIM_URL"
_RESULT_URL = "OMNIS_VALIDATION_CONSUMER_RESULT_URL"
_ARTIFACT_URL = "OMNIS_VALIDATION_CONSUMER_ARTIFACT_BASE_URL"
_CLAIM_KEY = "OMNIS_VALIDATION_CONSUMER_CLAIM_CREDENTIAL_PRIVATE_KEY_B64"
_RESULT_KEY = "OMNIS_VALIDATION_CONSUMER_RESULT_CREDENTIAL_PRIVATE_KEY_B64"
_ARTIFACT_KEY = "OMNIS_VALIDATION_CONSUMER_ARTIFACT_CREDENTIAL_PRIVATE_KEY_B64"
_SIGNING_KEY = "OMNIS_VALIDATION_CONSUMER_RESULT_SIGNING_PRIVATE_KEY_B64"
_SCHEDULER_KEYS = "OMNIS_VALIDATION_CONSUMER_SCHEDULER_PUBLIC_KEYS_JSON"
_RESULT_WORKER_IDS = "OMNIS_VALIDATION_CONSUMER_RESULT_WORKER_IDS_JSON"
_PROFILES = "OMNIS_VALIDATION_CONSUMER_PROFILES_JSON"
_REQUIRED = (
    _DSN, _TENANT, _PRINCIPAL, _WORKER, _CONSUMER, _ARTIFACTS,
    _CLAIM_URL, _RESULT_URL, _ARTIFACT_URL, _CLAIM_KEY, _RESULT_KEY, _ARTIFACT_KEY, _SIGNING_KEY,
    _SCHEDULER_KEYS, _RESULT_WORKER_IDS, _PROFILES,
)
_SHA256 = re.compile(r"[0-9a-f]{64}")
_WORKER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_IMAGE_REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9./:_-]{0,200}")


class ValidationConsumerRuntimeConfigurationError(ValueError):
    """The isolated queue consumer was enabled with unsafe or incomplete config."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _uuid(raw: str, name: str) -> str:
    try:
        canonical = str(UUID(raw))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValidationConsumerRuntimeConfigurationError(f"{name} must be a canonical UUID") from exc
    if canonical != raw:
        raise ValidationConsumerRuntimeConfigurationError(f"{name} must be a canonical UUID")
    return canonical


def _private_key(raw: str, name: str) -> Ed25519PrivateKey:
    if not isinstance(raw, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", raw):
        raise ValidationConsumerRuntimeConfigurationError(f"{name} must be an unpadded base64url Ed25519 seed")
    try:
        padded = raw + "=" * (-len(raw) % 4)
        seed = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise ValidationConsumerRuntimeConfigurationError(f"{name} encoding is invalid") from exc
    if len(seed) != 32 or base64.urlsafe_b64encode(seed).decode("ascii").rstrip("=") != raw:
        raise ValidationConsumerRuntimeConfigurationError(f"{name} must decode to exactly 32 canonical bytes")
    return Ed25519PrivateKey.from_private_bytes(seed)


def _public_keys(raw: str) -> dict[str, bytes]:
    try:
        values = json.loads(raw, object_pairs_hook=_unique_object)
    except (TypeError, ValueError) as exc:
        raise ValidationConsumerRuntimeConfigurationError(f"{_SCHEDULER_KEYS} must be JSON without duplicate keys") from exc
    if not isinstance(values, dict) or not values:
        raise ValidationConsumerRuntimeConfigurationError(f"{_SCHEDULER_KEYS} must be a non-empty object")
    result = {}
    for key_id, encoded in values.items():
        if not isinstance(key_id, str) or not _SHA256.fullmatch(key_id):
            raise ValidationConsumerRuntimeConfigurationError("scheduler public-key ID is invalid")
        if not isinstance(encoded, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", encoded):
            raise ValidationConsumerRuntimeConfigurationError("scheduler public key must be canonical base64url")
        try:
            padded = encoded + "=" * (-len(encoded) % 4)
            public_key = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
        except (ValueError, UnicodeError, binascii.Error) as exc:
            raise ValidationConsumerRuntimeConfigurationError("scheduler public key encoding is invalid") from exc
        if len(public_key) != 32 or hashlib_sha256(public_key) != key_id:
            raise ValidationConsumerRuntimeConfigurationError("scheduler public key does not match its key ID")
        result[key_id] = public_key
    return result


def hashlib_sha256(value: bytes) -> str:
    import hashlib
    return hashlib.sha256(value).hexdigest()


def _profiles(raw: str) -> tuple[dict[str, dict[str, str]], dict[str, ValidationPolicy]]:
    try:
        values = json.loads(raw, object_pairs_hook=_unique_object)
    except (TypeError, ValueError) as exc:
        raise ValidationConsumerRuntimeConfigurationError(f"{_PROFILES} must be JSON without duplicate keys") from exc
    if not isinstance(values, dict) or not values:
        raise ValidationConsumerRuntimeConfigurationError(f"{_PROFILES} must be a non-empty object")
    allowed = {}
    policies = {}
    for profile_id, value in values.items():
        if not isinstance(profile_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,100}", profile_id):
            raise ValidationConsumerRuntimeConfigurationError("profile ID is invalid")
        if not isinstance(value, dict) or set(value) != {
            "profile_version", "image_digest", "command_sha256", "image_repository", "commands"
        }:
            raise ValidationConsumerRuntimeConfigurationError("each profile must contain exactly five declared fields")
        version = value["profile_version"]
        digest = value["image_digest"]
        command_digest = value["command_sha256"]
        repository = value["image_repository"]
        commands_raw = value["commands"]
        if not isinstance(version, str) or not 1 <= len(version) <= 64:
            raise ValidationConsumerRuntimeConfigurationError("profile version is invalid")
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValidationConsumerRuntimeConfigurationError("profile image digest is invalid")
        if not isinstance(command_digest, str) or not _SHA256.fullmatch(command_digest):
            raise ValidationConsumerRuntimeConfigurationError("profile command digest is invalid")
        if not isinstance(repository, str) or not _IMAGE_REPOSITORY.fullmatch(repository) or "@" in repository:
            raise ValidationConsumerRuntimeConfigurationError("profile image repository is invalid")
        if not isinstance(commands_raw, list) or not 1 <= len(commands_raw) <= 16:
            raise ValidationConsumerRuntimeConfigurationError("profile commands must contain 1-16 argv vectors")
        commands = []
        for argv in commands_raw:
            if not isinstance(argv, list) or not 1 <= len(argv) <= 32:
                raise ValidationConsumerRuntimeConfigurationError("each profile command must contain 1-32 arguments")
            if any(not isinstance(arg, str) or not arg or len(arg) > 512 or "\x00" in arg for arg in argv):
                raise ValidationConsumerRuntimeConfigurationError("profile command argument is invalid")
            commands.append(tuple(argv))
        policy = ValidationPolicy(profile_id, repository + "@" + digest, tuple(commands))
        if command_vector_sha256(policy) != command_digest:
            raise ValidationConsumerRuntimeConfigurationError("profile command digest does not match fixed argv")
        allowed[profile_id] = {
            "profile_version": version,
            "image_digest": digest,
            "command_sha256": command_digest,
        }
        policies[profile_id] = policy
    return allowed, policies


def build_validation_queue_consumer_from_env(environ: Mapping[str, str] | None = None):
    """Build a consumer only when explicitly enabled and fully provisioned."""
    env = os.environ if environ is None else environ
    enabled = env.get(_ENABLED, "").strip().lower()
    present = [name for name in _REQUIRED if env.get(name)]
    if enabled not in {"", "true", "false"}:
        raise ValidationConsumerRuntimeConfigurationError(f"{_ENABLED} must be true or false")
    if enabled != "true":
        if present:
            state = "explicitly disabled" if enabled == "false" else "missing its enable flag"
            raise ValidationConsumerRuntimeConfigurationError(f"consumer settings are present while the consumer is {state}")
        return None
    dsn = env.get(_DSN, "").strip()
    if dsn:
        try:
            parsed_dsn = urlsplit(dsn)
            query = parse_qs(parsed_dsn.query, keep_blank_values=True)
            _ = parsed_dsn.port
        except ValueError as exc:
            raise ValidationConsumerRuntimeConfigurationError(
                f"{_DSN} is malformed"
            ) from exc
        if (
            parsed_dsn.scheme not in {"postgresql", "postgres"}
            or parsed_dsn.username != "omnis_validation_queue_consumer_login"
            or not parsed_dsn.hostname
            or parsed_dsn.fragment
            or query.get("sslmode") != ["verify-full"]
        ):
            raise ValidationConsumerRuntimeConfigurationError(
                f"{_DSN} must authenticate as omnis_validation_queue_consumer_login "
                "with sslmode=verify-full"
            )

    missing = [name for name in _REQUIRED if not env.get(name, "").strip()]
    if missing:
        raise ValidationConsumerRuntimeConfigurationError(
            "consumer settings are missing: " + ", ".join(missing)
        )
    tenant = _uuid(env[_TENANT].strip(), _TENANT)
    principal = _uuid(env[_PRINCIPAL].strip(), _PRINCIPAL)
    worker_id = env[_WORKER].strip()
    consumer_id = env[_CONSUMER].strip()
    if not _WORKER_ID.fullmatch(worker_id) or not _WORKER_ID.fullmatch(consumer_id):
        raise ValidationConsumerRuntimeConfigurationError("worker or consumer identity is invalid")

    claim_key = _private_key(env[_CLAIM_KEY].strip(), _CLAIM_KEY)
    result_key = _private_key(env[_RESULT_KEY].strip(), _RESULT_KEY)
    artifact_key = _private_key(env[_ARTIFACT_KEY].strip(), _ARTIFACT_KEY)
    signing_key = _private_key(env[_SIGNING_KEY].strip(), _SIGNING_KEY)
    scheduler_keys = _public_keys(env[_SCHEDULER_KEYS])
    allowed_profiles, policies = _profiles(env[_PROFILES])
    try:
        worker_key_map = json.loads(env[_RESULT_WORKER_IDS], object_pairs_hook=_unique_object)
    except (TypeError, ValueError) as exc:
        raise ValidationConsumerRuntimeConfigurationError(
            f"{_RESULT_WORKER_IDS} must be JSON without duplicate keys"
        ) from exc
    if not isinstance(worker_key_map, dict) or not worker_key_map:
        raise ValidationConsumerRuntimeConfigurationError(f"{_RESULT_WORKER_IDS} must be a non-empty object")
    if any(not isinstance(key, str) or not _SHA256.fullmatch(key)
           or not isinstance(value, str) or not _WORKER_ID.fullmatch(value)
           for key, value in worker_key_map.items()):
        raise ValidationConsumerRuntimeConfigurationError("worker result key-ID mapping is invalid")

    from .validation_protocol import key_id_for_public_key, public_key_bytes
    signing_key_id = key_id_for_public_key(public_key_bytes(signing_key))
    if worker_key_map.get(signing_key_id) != worker_id:
        raise ValidationConsumerRuntimeConfigurationError(
            "worker result signing key is not provisioned for this worker identity"
        )

    runner = DockerValidationRunner()
    try:
        runner.preflight()
    except ValidationWorkerError as exc:
        raise ValidationConsumerRuntimeConfigurationError(
            "Docker daemon preflight failed before queue consumption"
        ) from exc

    queue = PostgresValidationQueue(
        dsn, tenant_id=tenant, principal_id=principal
    )
    signed_worker = SignedValidationWorker(
        runner=runner,
        worker_id=worker_id,
        worker_private_key=signing_key,
        trusted_scheduler_keys=scheduler_keys,
        expected_audience=worker_id,
        allowed_profiles=allowed_profiles,
    )
    transport = WorkerHTTPSControlPlaneClient(
        claim_url=env[_CLAIM_URL].strip(),
        result_url=env[_RESULT_URL].strip(),
    )

    def claim_credential(attempt_id: str) -> str:
        return issue_worker_credential(
            worker_id=worker_id,
            attempt_id=attempt_id,
            private_key=claim_key,
            audience=WORKER_CREDENTIAL_AUDIENCE,
        )

    def artifact_credential(attempt_id: str) -> str:
        return issue_worker_credential(
            worker_id=worker_id,
            attempt_id=attempt_id,
            private_key=artifact_key,
            audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
        )

    artifact_store = RemoteValidationArtifactStore(
        base_url=env[_ARTIFACT_URL].strip(),
        root=env[_ARTIFACTS].strip(),
        credential_for_attempt=artifact_credential,
    )

    def result_credential(attempt_id: str) -> str:
        return issue_worker_credential(
            worker_id=worker_id,
            attempt_id=attempt_id,
            private_key=result_key,
            audience=WORKER_RESULT_CREDENTIAL_AUDIENCE,
        )

    return ValidationQueueConsumer(
        queue=queue,
        artifact_store=artifact_store,
        signed_worker=signed_worker,
        worker_id=worker_id,
        consumer_id=consumer_id,
        policy_resolver=policies.__getitem__,
        claim_transport=transport.claim,
        result_transport=transport.submit_result,
        claim_credential=claim_credential,
        result_credential=result_credential,
    )


def main(
    argv=None,
    *,
    environ: Mapping[str, str] | None = None,
    consumer_builder=None,
    monotonic=time.monotonic,
    wait_fn=None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="omnis-validation-consumer",
        description="Run the isolated OMNIS validation queue consumer.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="process at most one queue delivery and then exit (for disposable worker VMs)",
    )
    parser.add_argument("--wait-seconds", type=int, default=900)
    parser.add_argument("--poll-interval-seconds", type=float, default=2.0)
    args = parser.parse_args(argv)
    if not 1 <= args.wait_seconds <= 3600:
        parser.error("--wait-seconds must be between 1 and 3600")
    if not 0.25 <= args.poll_interval_seconds <= 60:
        parser.error("--poll-interval-seconds must be between 0.25 and 60")

    builder = consumer_builder or build_validation_queue_consumer_from_env
    consumer = builder(environ)
    if consumer is None:
        print(f"{_ENABLED}=true is required; consumer remains disabled")
        return 2

    stop = threading.Event()

    def request_stop(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    wait = wait_fn or (lambda event, seconds: event.wait(seconds))

    if not args.once:
        consumer.run_forever(stop_event=stop)
        return 0

    deadline = monotonic() + args.wait_seconds
    while not stop.is_set():
        try:
            outcomes = consumer.run_once(limit=1, cancel_event=stop)
        except Exception as exc:
            print(json.dumps({"state": "consumer_error", "error_type": type(exc).__name__}))
            return 1
        if outcomes:
            outcome = outcomes[0]
            print(json.dumps({
                "attempt_id": outcome.attempt_id,
                "state": outcome.state,
            }, sort_keys=True))
            return 0 if outcome.state == "acknowledged" else 1
        remaining = deadline - monotonic()
        if remaining <= 0:
            print(json.dumps({"state": "no_delivery_timeout"}))
            return 2
        wait(stop, min(args.poll_interval_seconds, remaining))
    return 130


if __name__ == "__main__":
    raise SystemExit(main())
