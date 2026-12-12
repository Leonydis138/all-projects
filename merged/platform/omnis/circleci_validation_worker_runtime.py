"""One-attempt CircleCI worker: OIDC exchange, claim, sandbox, signed result.

This process has no database connection. It uses a CircleCI V3 OIDC token to
obtain a short-lived claim credential, claims exactly one persisted attempt,
downloads verified artifacts, runs the fixed digest-pinned policy in Docker,
and submits a signed result over HTTPS.
"""
from __future__ import annotations

import json
import os
import re
import signal
import threading
from collections.abc import Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from .signed_validation_worker import SignedValidationWorker
from .validation_protocol import (
    canonical_json,
    key_id_for_public_key,
    public_key_bytes,
    sha256_hex,
    verify_manifest_signature,
)
from .validation_queue_consumer import ValidationConsumerError, ValidationQueueConsumer
from .validation_remote_artifacts import RemoteValidationArtifactStore
from .validation_worker import DockerValidationRunner
from .validation_worker_consumer_runtime import (
    ValidationConsumerRuntimeConfigurationError,
    _private_key,
    _profiles,
    _public_keys,
    _unique_object,
)
from .validation_worker_credentials import (
    WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    WORKER_RESULT_CREDENTIAL_AUDIENCE,
    issue_worker_credential,
)
from .validation_worker_https import WorkerHTTPSControlPlaneClient

_ENABLED = "OMNIS_CIRCLECI_WORKER_ENABLED"
_EXCHANGE_URL = "OMNIS_CIRCLECI_WORKER_CREDENTIAL_EXCHANGE_URL"
_EXCHANGE_SECRET = "OMNIS_CIRCLECI_WORKER_EXCHANGE_TRANSPORT_SECRET"
_CLAIM_URL = "OMNIS_CIRCLECI_WORKER_CLAIM_URL"
_RESULT_URL = "OMNIS_CIRCLECI_WORKER_RESULT_URL"
_ARTIFACT_URL = "OMNIS_CIRCLECI_WORKER_ARTIFACT_BASE_URL"
_ARTIFACT_ROOT = "OMNIS_CIRCLECI_WORKER_ARTIFACT_ROOT"
_WORKER_ID = "OMNIS_CIRCLECI_WORKER_ID"
_JOB_NAME = "OMNIS_CIRCLECI_WORKER_JOB_NAME"
_RESULT_KEY = "OMNIS_CIRCLECI_WORKER_RESULT_CREDENTIAL_PRIVATE_KEY_B64"
_ARTIFACT_KEY = "OMNIS_CIRCLECI_WORKER_ARTIFACT_CREDENTIAL_PRIVATE_KEY_B64"
_SIGNING_KEY = "OMNIS_CIRCLECI_WORKER_RESULT_SIGNING_PRIVATE_KEY_B64"
_SCHEDULER_KEYS = "OMNIS_CIRCLECI_WORKER_SCHEDULER_PUBLIC_KEYS_JSON"
_RESULT_WORKER_IDS = "OMNIS_CIRCLECI_WORKER_RESULT_WORKER_IDS_JSON"
_PROFILES = "OMNIS_CIRCLECI_WORKER_PROFILES_JSON"
_ATTEMPT = "OMNIS_CIRCLECI_WORKER_ATTEMPT_ID"
_SNAPSHOT = "OMNIS_CIRCLECI_WORKER_SNAPSHOT_SHA256"
_PATCH = "OMNIS_CIRCLECI_WORKER_PATCH_SHA256"
_REQUIRED = (
    _EXCHANGE_URL, _EXCHANGE_SECRET, _CLAIM_URL, _RESULT_URL, _ARTIFACT_URL,
    _ARTIFACT_ROOT, _WORKER_ID, _JOB_NAME, _RESULT_KEY, _ARTIFACT_KEY,
    _SIGNING_KEY, _SCHEDULER_KEYS, _RESULT_WORKER_IDS, _PROFILES,
)
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_WORKER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MAX_EXCHANGE_RESPONSE_BYTES = 16 * 1024


class CircleCIValidationWorkerConfigurationError(ValueError):
    """The one-attempt CircleCI worker is disabled or incompletely configured."""


class CircleCIValidationWorkerError(RuntimeError):
    """A single CircleCI validation attempt could not be safely completed."""


class _NoRedirectHandler(HTTPRedirectHandler):
    """Never forward an OIDC bearer token or exchange secret to a redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _canonical_uuid(value: str, field: str) -> str:
    try:
        normalized = str(UUID(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise CircleCIValidationWorkerError(f"{field} must be a canonical UUID") from exc
    if normalized != value:
        raise CircleCIValidationWorkerError(f"{field} must be a canonical UUID")
    return normalized


def _https_endpoint(value: str, field: str, expected_path: str) -> str:
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) <= 32 or ord(c) == 127 for c in value):
        raise CircleCIValidationWorkerConfigurationError(f"{field} must be a clean HTTPS endpoint")
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError as exc:
        raise CircleCIValidationWorkerConfigurationError(f"{field} must be a valid HTTPS endpoint") from exc
    if (
        parsed.scheme != "https" or not parsed.hostname
        or parsed.username is not None or parsed.password is not None
        or parsed.query or parsed.fragment or parsed.path != expected_path
    ):
        raise CircleCIValidationWorkerConfigurationError(
            f"{field} must use HTTPS and the exact {expected_path} route"
        )
    return value


def _unique_json(raw: bytes) -> dict:
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError, TypeError) as exc:
        raise CircleCIValidationWorkerError("credential exchange response is invalid JSON") from exc
    if not isinstance(value, dict):
        raise CircleCIValidationWorkerError("credential exchange response must be an object")
    return value


class CircleCICredentialExchangeClient:
    """Obtain a one-use worker claim credential using a CircleCI V3 OIDC token."""

    def __init__(self, *, url: str, transport_secret: str, timeout_seconds: int = 15):
        self.url = _https_endpoint(
            url, _EXCHANGE_URL, "/v1/internal/validation/circleci/credential"
        )
        if not isinstance(transport_secret, str) or not 32 <= len(transport_secret) <= 512:
            raise CircleCIValidationWorkerConfigurationError(
                f"{_EXCHANGE_SECRET} must contain 32-512 characters"
            )
        if not 1 <= timeout_seconds <= 60:
            raise CircleCIValidationWorkerConfigurationError("exchange timeout is invalid")
        self.transport_secret = transport_secret
        self.timeout_seconds = timeout_seconds
        self.opener = build_opener(_NoRedirectHandler())

    def exchange(self, *, attempt_id: str, oidc_token: str) -> str:
        attempt = _canonical_uuid(attempt_id, "attempt_id")
        if not isinstance(oidc_token, str) or not 1 <= len(oidc_token) <= 16384 or oidc_token != oidc_token.strip():
            raise CircleCIValidationWorkerError("CircleCI V3 OIDC token is missing or malformed")
        body = json.dumps({"attempt_id": attempt}, separators=(",", ":")).encode("utf-8")
        request = Request(
            self.url,
            data=body,
            method="POST",
            headers={
                "Authorization": "Bearer " + oidc_token,
                "X-OMNIS-CircleCI-Exchange-Key": self.transport_secret,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with self.opener.open(request, timeout=self.timeout_seconds) as response:
                if response.status != 200:
                    raise CircleCIValidationWorkerError("credential exchange was not accepted")
                raw = response.read(_MAX_EXCHANGE_RESPONSE_BYTES + 1)
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            raise CircleCIValidationWorkerError("credential exchange transport failed") from exc
        if len(raw) > _MAX_EXCHANGE_RESPONSE_BYTES:
            raise CircleCIValidationWorkerError("credential exchange response exceeded its size limit")
        result = _unique_json(raw)
        if set(result) != {"credential", "token_type", "expires_in"}:
            raise CircleCIValidationWorkerError("credential exchange response fields are invalid")
        credential = result.get("credential")
        expires = result.get("expires_in")
        if (
            not isinstance(credential, str) or not 1 <= len(credential) <= 8192
            or credential != credential.strip() or " " in credential
            or result.get("token_type") != "Bearer"
            or isinstance(expires, bool) or not isinstance(expires, int)
            or not 1 <= expires <= 300
        ):
            raise CircleCIValidationWorkerError("credential exchange response is malformed")
        return credential


class CircleCIValidationAttemptWorker:
    """Execute exactly one OIDC-bound attempt without a queue or database login."""

    def __init__(
        self,
        *,
        worker_id: str,
        exchange: Callable[..., str],
        claim_transport: Callable[..., Mapping],
        result_transport: Callable[..., Mapping],
        artifact_store: RemoteValidationArtifactStore,
        signed_worker: SignedValidationWorker,
        policy_resolver: Callable[[str], object],
        result_credential: Callable[[str], str],
        manifest_verifier: Callable[[Mapping], Mapping],
    ):
        if not isinstance(worker_id, str) or not _WORKER_NAME.fullmatch(worker_id):
            raise ValueError("worker_id is invalid")
        for name, value in {
            "exchange": exchange,
            "claim_transport": claim_transport,
            "result_transport": result_transport,
            "policy_resolver": policy_resolver,
            "result_credential": result_credential,
            "manifest_verifier": manifest_verifier,
        }.items():
            if not callable(value):
                raise ValueError(f"{name} must be callable")
        if not callable(getattr(artifact_store, "get", None)) or not callable(getattr(artifact_store, "delete", None)):
            raise ValueError("a private remote artifact store is required")
        if not callable(getattr(signed_worker, "execute", None)):
            raise ValueError("a signed validation worker is required")
        self.worker_id = worker_id
        self.exchange = exchange
        self.claim_transport = claim_transport
        self.result_transport = result_transport
        self.artifact_store = artifact_store
        self.signed_worker = signed_worker
        self.policy_resolver = policy_resolver
        self.result_credential = result_credential
        self.manifest_verifier = manifest_verifier

    def run_attempt(
        self,
        *,
        attempt_id: str,
        expected_snapshot_sha256: str,
        expected_patch_sha256: str,
        oidc_token: str,
        cancel_event: threading.Event | None = None,
    ) -> Mapping:
        attempt = _canonical_uuid(attempt_id, "attempt_id")
        if (
            not isinstance(expected_snapshot_sha256, str) or not _SHA256.fullmatch(expected_snapshot_sha256)
            or not isinstance(expected_patch_sha256, str) or not _SHA256.fullmatch(expected_patch_sha256)
        ):
            raise CircleCIValidationWorkerError("pipeline snapshot or patch digest is malformed")
        if cancel_event is not None and cancel_event.is_set():
            raise CircleCIValidationWorkerError("worker was cancelled before credential exchange")

        claim_credential = self.exchange(attempt_id=attempt, oidc_token=oidc_token)
        if cancel_event is not None and cancel_event.is_set():
            raise CircleCIValidationWorkerError("worker was cancelled before dispatch claim")
        claim = self.claim_transport({"attempt_id": attempt}, claim_credential)
        if not isinstance(claim, Mapping) or set(claim) != {
            "tenant_id", "job_id", "attempt_id", "worker_id", "manifest_sha256", "signed_manifest"
        }:
            raise CircleCIValidationWorkerError("dispatch claim response fields are invalid")
        tenant_id = _canonical_uuid(claim["tenant_id"], "tenant_id")
        job_id = _canonical_uuid(claim["job_id"], "job_id")
        if not isinstance(claim["manifest_sha256"], str) or not _SHA256.fullmatch(claim["manifest_sha256"]):
            raise CircleCIValidationWorkerError("dispatch claim manifest digest is malformed")
        message = {
            "tenant_id": tenant_id,
            "job_id": job_id,
            "attempt_id": attempt,
            "worker_id": self.worker_id,
            "manifest_sha256": claim["manifest_sha256"],
        }
        if claim.get("attempt_id") != attempt or claim.get("worker_id") != self.worker_id:
            raise CircleCIValidationWorkerError("dispatch claim identity does not match this worker")
        try:
            manifest = ValidationQueueConsumer._validate_claim_response(claim, message)
        except ValidationConsumerError as exc:
            raise CircleCIValidationWorkerError(
                "claimed manifest identity does not match the persisted attempt"
            ) from exc
        manifest_digest = sha256_hex(canonical_json(manifest))
        if manifest_digest != claim["manifest_sha256"]:
            raise CircleCIValidationWorkerError("claimed manifest digest does not match its signed content")
        try:
            payload = self.manifest_verifier(manifest)
        except Exception as exc:
            raise CircleCIValidationWorkerError("scheduler manifest signature or policy verification failed") from exc
        if not isinstance(payload, Mapping) or (
            payload.get("source_tree_sha256") != expected_snapshot_sha256
            or payload.get("patch_sha256") != expected_patch_sha256
            or payload.get("attempt_id") != attempt
            or payload.get("audience") != self.worker_id
            or payload.get("tenant_id") != tenant_id
            or payload.get("job_id") != job_id
        ):
            raise CircleCIValidationWorkerError("signed manifest does not match pipeline attempt parameters")

        artifact = None
        try:
            artifact = self.artifact_store.get(
                attempt,
                expected_source_tree_sha256=expected_snapshot_sha256,
                expected_patch_sha256=expected_patch_sha256,
            )
            if (
                artifact.source_tree_sha256 != expected_snapshot_sha256
                or artifact.patch_sha256 != expected_patch_sha256
            ):
                raise CircleCIValidationWorkerError("downloaded artifact digests differ from the signed manifest")
            policy = self.policy_resolver(payload.get("profile_id"))
            if cancel_event is not None and cancel_event.is_set():
                raise CircleCIValidationWorkerError("worker was cancelled before sandbox execution")
            signed_result = self.signed_worker.execute(
                manifest_document=dict(manifest),
                repository_snapshot=str(artifact.snapshot_path),
                patch=artifact.patch,
                policy=policy,
                cancel_event=cancel_event,
            )
            result_payload = signed_result.get("payload") if isinstance(signed_result, Mapping) else None
            if (
                not isinstance(result_payload, Mapping)
                or not isinstance(signed_result.get("signature"), Mapping)
                or result_payload.get("attempt_id") != attempt
                or result_payload.get("manifest_sha256") != claim["manifest_sha256"]
                or result_payload.get("worker_id") != self.worker_id
                or result_payload.get("cleanup_verified") is not True
                or result_payload.get("status") not in {"passed", "failed", "blocked"}
            ):
                raise CircleCIValidationWorkerError("signed worker result identity or status is invalid")
            envelope = {
                "schema": "omnis-validation-result-submission-v1",
                "tenant_id": message["tenant_id"],
                "job_id": message["job_id"],
                "manifest_document": dict(manifest),
                "result_document": dict(signed_result),
            }
            result_token = self.result_credential(attempt)
            receipt = self.result_transport(envelope, result_token)
            try:
                return ValidationQueueConsumer._validate_result_receipt(
                    receipt, message, expected_status=result_payload["status"]
                )
            except ValidationConsumerError as exc:
                raise CircleCIValidationWorkerError(
                    "result collector receipt is missing or not bound to this attempt"
                ) from exc
        finally:
            if artifact is not None:
                try:
                    self.artifact_store.delete(attempt)
                except Exception:
                    # The CircleCI machine is ephemeral; never mask a durable
                    # result receipt with local-workspace cleanup failure.
                    pass


def build_circleci_validation_worker_from_env(environ: Mapping[str, str] | None = None):
    """Build the one-attempt worker only with complete, explicit settings."""
    env = os.environ if environ is None else environ
    enabled = env.get(_ENABLED, "").strip().lower()
    present = [name for name in _REQUIRED if env.get(name, "").strip()]
    if enabled not in {"", "true", "false"}:
        raise CircleCIValidationWorkerConfigurationError(f"{_ENABLED} must be true or false")
    if enabled != "true":
        if present:
            state = "explicitly disabled" if enabled == "false" else "missing its enable flag"
            raise CircleCIValidationWorkerConfigurationError(
                f"CircleCI worker settings are present while the worker is {state}"
            )
        return None
    missing = [name for name in _REQUIRED if not env.get(name, "").strip()]
    if missing:
        raise CircleCIValidationWorkerConfigurationError(
            "CircleCI worker settings are missing: " + ", ".join(missing)
        )
    worker_id = env[_WORKER_ID].strip()
    if not _WORKER_NAME.fullmatch(worker_id):
        raise CircleCIValidationWorkerConfigurationError(f"{_WORKER_ID} is invalid")
    job_name = env[_JOB_NAME].strip()
    if job_name != "omnis-validation-attempt" or env.get("CIRCLE_JOB", "").strip() != job_name:
        raise CircleCIValidationWorkerConfigurationError(
            f"{_JOB_NAME} and CIRCLE_JOB must both equal omnis-validation-attempt"
        )
    if not env.get("CIRCLE_OIDC_TOKEN_V3", "").strip():
        raise CircleCIValidationWorkerConfigurationError(
            "CIRCLE_OIDC_TOKEN_V3 is required; V1/V2 tokens are not accepted"
        )
    try:
        result_key = _private_key(env[_RESULT_KEY].strip(), _RESULT_KEY)
        artifact_key = _private_key(env[_ARTIFACT_KEY].strip(), _ARTIFACT_KEY)
        signing_key = _private_key(env[_SIGNING_KEY].strip(), _SIGNING_KEY)
        scheduler_keys = _public_keys(env[_SCHEDULER_KEYS])
        allowed_profiles, policies = _profiles(env[_PROFILES])
        result_worker_ids = json.loads(env[_RESULT_WORKER_IDS], object_pairs_hook=_unique_object)
    except (ValidationConsumerRuntimeConfigurationError, TypeError, ValueError) as exc:
        raise CircleCIValidationWorkerConfigurationError(
            "CircleCI worker key/profile configuration is invalid"
        ) from exc
    if (
        not isinstance(result_worker_ids, dict) or not result_worker_ids
        or any(
            not isinstance(key, str) or not _SHA256.fullmatch(key)
            or not isinstance(value, str) or not _WORKER_NAME.fullmatch(value)
            for key, value in result_worker_ids.items()
        )
    ):
        raise CircleCIValidationWorkerConfigurationError(
            f"{_RESULT_WORKER_IDS} must map SHA-256 key IDs to worker identities"
        )
    signing_key_id = key_id_for_public_key(public_key_bytes(signing_key))
    if result_worker_ids.get(signing_key_id) != worker_id:
        raise CircleCIValidationWorkerConfigurationError(
            "result signing key is not mapped to the configured worker identity"
        )
    key_bytes = {
        public_key_bytes(result_key),
        public_key_bytes(artifact_key),
        public_key_bytes(signing_key),
    }
    if len(key_bytes) != 3:
        raise CircleCIValidationWorkerConfigurationError(
            "result credential, artifact credential, and result signing keys must be distinct"
        )
    try:
        exchange = CircleCICredentialExchangeClient(
            url=env[_EXCHANGE_URL].strip(),
            transport_secret=env[_EXCHANGE_SECRET].strip(),
        )
        claim_url = _https_endpoint(
            env[_CLAIM_URL].strip(), _CLAIM_URL,
            "/v1/internal/validation/circleci/dispatch/claim",
        )
        result_url = _https_endpoint(
            env[_RESULT_URL].strip(), _RESULT_URL,
            "/v1/internal/validation/results",
        )
        artifact_url = _https_endpoint(
            env[_ARTIFACT_URL].strip(), _ARTIFACT_URL, "/v1"
        )
        transport = WorkerHTTPSControlPlaneClient(
            claim_url=claim_url,
            result_url=result_url,
        )
        artifact_store = RemoteValidationArtifactStore(
            base_url=artifact_url,
            root=env[_ARTIFACT_ROOT].strip(),
            credential_for_attempt=lambda attempt: issue_worker_credential(
                worker_id=worker_id,
                attempt_id=attempt,
                private_key=artifact_key,
                audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
            ),
        )
        signed_worker = SignedValidationWorker(
            runner=DockerValidationRunner(),
            worker_id=worker_id,
            worker_private_key=signing_key,
            trusted_scheduler_keys=scheduler_keys,
            expected_audience=worker_id,
            allowed_profiles=allowed_profiles,
        )
    except (TypeError, ValueError) as exc:
        raise CircleCIValidationWorkerConfigurationError(
            "CircleCI worker transport or sandbox configuration is invalid"
        ) from exc

    def result_credential(attempt: str) -> str:
        return issue_worker_credential(
            worker_id=worker_id,
            attempt_id=attempt,
            private_key=result_key,
            audience=WORKER_RESULT_CREDENTIAL_AUDIENCE,
        )

    return CircleCIValidationAttemptWorker(
        worker_id=worker_id,
        exchange=exchange.exchange,
        claim_transport=transport.claim,
        result_transport=transport.submit_result,
        artifact_store=artifact_store,
        signed_worker=signed_worker,
        policy_resolver=policies.__getitem__,
        result_credential=result_credential,
        manifest_verifier=lambda document: verify_manifest_signature(
            dict(document),
            scheduler_keys,
            expected_audience=worker_id,
            allowed_profiles=allowed_profiles,
        ),
    )


def main() -> None:
    worker = build_circleci_validation_worker_from_env()
    if worker is None:
        raise SystemExit(f"{_ENABLED}=true is required")
    attempt = _canonical_uuid(os.environ.get(_ATTEMPT, ""), "attempt_id")
    snapshot = os.environ.get(_SNAPSHOT, "").strip()
    patch = os.environ.get(_PATCH, "").strip()
    oidc_token = os.environ.get("CIRCLE_OIDC_TOKEN_V3", "")
    stop = threading.Event()

    def request_stop(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    receipt = worker.run_attempt(
        attempt_id=attempt,
        expected_snapshot_sha256=snapshot,
        expected_patch_sha256=patch,
        oidc_token=oidc_token,
        cancel_event=stop,
    )
    print(json.dumps({
        "attempt_id": attempt,
        "validation_id": receipt["validation_id"],
        "status": receipt["status"],
        "idempotent_replay": receipt["idempotent_replay"],
    }, sort_keys=True))


if __name__ == "__main__":
    main()
