"""mTLS-gated remote worker execution service for signed OMNIS dispatches."""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from threading import Lock
from typing import Any, Mapping, Protocol

from cryptography import x509
from cryptography.hazmat.primitives import hashes

from .repository_intake import ValidationRepositorySnapshotIntake
from .signed_validation_worker import SignedValidationWorker
from .validation_dispatch_publisher import parse_validation_dispatch_message
from .validation_protocol import (
    ValidationProtocolError,
    canonical_json,
    sha256_hex,
    verify_manifest_signature,
)
from .validation_worker import ValidationPolicy


_MAX_PATCH_BYTES = 100 * 1024


class WorkerTransportIdentityError(RuntimeError):
    """The control-plane mTLS client identity could not be verified."""


class ValidationWorkerExecutionError(RuntimeError):
    """A remote worker execution did not complete signed evidence collection."""


class ASGIMTLSClientCertificateVerifier:
    """Pin verified mTLS client leaf certificates exposed by the ASGI TLS extension.

    The ASGI server must require client certificates and validate their chain
    against the configured CA before populating the TLS extension. No forwarded
    HTTP header is trusted for transport identity.
    """

    def __init__(self, trusted_fingerprints: Mapping[str, str]) -> None:
        if not isinstance(trusted_fingerprints, Mapping) or not trusted_fingerprints:
            raise ValueError("trusted mTLS certificate fingerprints are required")
        normalized = {}
        for fingerprint, identity in trusted_fingerprints.items():
            if not isinstance(fingerprint, str) or not re.fullmatch(
                r"(?:[0-9a-fA-F]{2}:?){32}", fingerprint
            ):
                raise ValueError("mTLS certificate fingerprint must be SHA-256 hex")
            if not isinstance(identity, str) or not identity.strip():
                raise ValueError("mTLS certificate identity is required")
            normalized[fingerprint.replace(":", "").lower()] = identity
        self.trusted_fingerprints = normalized

    def verify(self, request: Any) -> str:
        scope = getattr(request, "scope", None)
        extensions = scope.get("extensions") if isinstance(scope, Mapping) else None
        tls = extensions.get("tls") if isinstance(extensions, Mapping) else None
        if not isinstance(tls, Mapping) or tls.get("client_cert_error"):
            raise WorkerTransportIdentityError("verified ASGI TLS client certificate is unavailable")
        certificate = tls.get("client_cert")
        if certificate is None:
            chain = tls.get("client_cert_chain")
            if isinstance(chain, (list, tuple)) and chain:
                certificate = chain[0]
        if isinstance(certificate, str):
            certificate = certificate.encode("ascii", errors="strict")
        if not isinstance(certificate, bytes) or not certificate:
            raise WorkerTransportIdentityError("ASGI TLS extension did not provide a client certificate")
        try:
            if b"-----BEGIN CERTIFICATE-----" in certificate:
                parsed = x509.load_pem_x509_certificate(certificate)
            else:
                parsed = x509.load_der_x509_certificate(certificate)
            fingerprint = parsed.fingerprint(hashes.SHA256()).hex()
        except Exception as exc:
            raise WorkerTransportIdentityError("mTLS client certificate is malformed") from exc
        identity = self.trusted_fingerprints.get(fingerprint)
        if identity is None:
            raise WorkerTransportIdentityError("mTLS client certificate is not pinned")
        return identity


class WorkerControlPlaneIdentityVerifier(Protocol):
    """Adapter that extracts and verifies the mTLS client identity from ASGI."""

    def verify(self, request: Any) -> str:
        """Return the configured control-plane identity after certificate checks."""
        ...


class _ArchiveOnlyProvider:
    """Satisfy the intake contract without enabling repository network access."""

    def resolve_commit(self, repository: str, base_ref: str) -> str:
        raise RuntimeError("archive-only worker cannot resolve repository refs")

    def download_archive(self, repository: str, commit_sha: str) -> bytes:
        raise RuntimeError("archive-only worker cannot download repository archives")


class ValidationWorkerExecutionService:
    """Claim, verify, execute, sign, and submit one remote worker attempt."""

    def __init__(
        self,
        *,
        worker: SignedValidationWorker,
        claim_client: Any,
        result_submitter: Any,
        policies: Mapping[str, ValidationPolicy],
        identity_verifier: WorkerControlPlaneIdentityVerifier,
        allowed_control_plane_identities: set[str] | frozenset[str],
        temp_root: str | Path,
        max_archive_bytes: int = 25 * 1024 * 1024,
        max_workspace_bytes: int = 128 * 1024 * 1024,
        max_entries: int = 20_000,
        max_patch_bytes: int = _MAX_PATCH_BYTES,
    ) -> None:
        if not callable(getattr(worker, "execute", None)) or not getattr(worker, "worker_id", None):
            raise ValueError("signed validation worker is required")
        if not callable(getattr(claim_client, "claim", None)):
            raise ValueError("worker dispatch claim client is required")
        if not callable(getattr(result_submitter, "submit", None)):
            raise ValueError("signed result submitter is required")
        if not isinstance(policies, Mapping) or not policies:
            raise ValueError("server-owned validation policies are required")
        if not callable(getattr(identity_verifier, "verify", None)):
            raise ValueError("mTLS control-plane identity verifier is required")
        if not isinstance(allowed_control_plane_identities, (set, frozenset)):
            raise ValueError("allowed control-plane identities must be a set")
        identities = frozenset(allowed_control_plane_identities)
        if not identities or any(not isinstance(item, str) or not item.strip() for item in identities):
            raise ValueError("allowed control-plane identities are required")
        if isinstance(max_archive_bytes, bool) or not isinstance(max_archive_bytes, int) or not 1024 <= max_archive_bytes <= 100 * 1024 * 1024:
            raise ValueError("archive limit is invalid")
        if isinstance(max_workspace_bytes, bool) or not isinstance(max_workspace_bytes, int) or not 1024 <= max_workspace_bytes <= 512 * 1024 * 1024:
            raise ValueError("workspace limit is invalid")
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or not 1 <= max_entries <= 50_000:
            raise ValueError("archive entry limit is invalid")
        if isinstance(max_patch_bytes, bool) or not isinstance(max_patch_bytes, int) or not 1 <= max_patch_bytes <= _MAX_PATCH_BYTES:
            raise ValueError("patch limit is invalid")
        root = Path(temp_root)
        if root.is_symlink():
            raise ValueError("worker temp root must not be a symlink")
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not root.is_dir():
            raise ValueError("worker temp root must be a directory")
        root.chmod(0o700)
        self.worker = worker
        self.claim_client = claim_client
        self.result_submitter = result_submitter
        self.policies = dict(policies)
        self.identity_verifier = identity_verifier
        self.allowed_control_plane_identities = identities
        self.temp_root = root
        self.max_archive_bytes = max_archive_bytes
        self.max_workspace_bytes = max_workspace_bytes
        self.max_entries = max_entries
        self.max_patch_bytes = max_patch_bytes
        self._execution_lock = Lock()

    def verify_control_plane_identity(self, request: Any) -> str:
        try:
            identity = self.identity_verifier.verify(request)
        except Exception as exc:
            raise WorkerTransportIdentityError("control-plane mTLS identity verification failed") from exc
        if not isinstance(identity, str) or identity not in self.allowed_control_plane_identities:
            raise WorkerTransportIdentityError("control-plane identity is not authorized")
        return identity

    def execute(
        self,
        *,
        queue_message: Mapping[str, str],
        patch: str,
        snapshot_archive: bytes,
    ) -> dict[str, str]:
        """Run one attempt only after an authenticated, single-use worker claim."""
        try:
            message = parse_validation_dispatch_message(queue_message).to_dict()
        except Exception as exc:
            raise ValidationWorkerExecutionError("queue envelope is invalid") from exc
        if message["worker_id"] != self.worker.worker_id:
            raise ValidationWorkerExecutionError("queue envelope targets another worker")
        if not isinstance(patch, str):
            raise ValidationWorkerExecutionError("patch must be UTF-8 text")
        try:
            patch_bytes = patch.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValidationWorkerExecutionError("patch is not valid UTF-8") from exc
        if len(patch_bytes) > self.max_patch_bytes:
            raise ValidationWorkerExecutionError("patch exceeds the worker input limit")
        if not isinstance(snapshot_archive, bytes) or not snapshot_archive:
            raise ValidationWorkerExecutionError("snapshot archive is required")
        if len(snapshot_archive) > self.max_archive_bytes:
            raise ValidationWorkerExecutionError("snapshot archive exceeds the worker input limit")

        with self._execution_lock:
            try:
                claim = self.claim_client.claim(message)
                if (
                    not isinstance(claim, Mapping)
                    or claim.get("tenant_id") != message["tenant_id"]
                    or claim.get("job_id") != message["job_id"]
                    or claim.get("attempt_id") != message["attempt_id"]
                    or claim.get("worker_id") != message["worker_id"]
                    or str(claim.get("manifest_sha256", "")).strip() != message["manifest_sha256"]
                    or claim.get("state") != "running"
                ):
                    raise ValidationWorkerExecutionError("claim response identity mismatch")
                manifest_document = claim["signed_manifest"]
                if not isinstance(manifest_document, Mapping):
                    raise ValidationWorkerExecutionError("claim did not return a signed manifest")
                manifest_digest = sha256_hex(canonical_json(dict(manifest_document)))
                if manifest_digest != message["manifest_sha256"]:
                    raise ValidationWorkerExecutionError("claimed manifest digest differs from queue envelope")
                manifest = verify_manifest_signature(
                    dict(manifest_document),
                    self.worker.trusted_scheduler_keys,
                    expected_audience=self.worker.expected_audience,
                    allowed_profiles=self.worker.allowed_profiles,
                )
            except (ValidationProtocolError, KeyError, TypeError, ValueError) as exc:
                raise ValidationWorkerExecutionError("signed dispatch claim could not be verified") from exc
            except Exception as exc:
                if isinstance(exc, ValidationWorkerExecutionError):
                    raise
                raise ValidationWorkerExecutionError("worker dispatch claim failed") from exc

            identity_matches = (
                manifest.get("tenant_id") == message["tenant_id"]
                and manifest.get("job_id") == message["job_id"]
                and manifest.get("attempt_id") == message["attempt_id"]
                and manifest.get("audience") == self.worker.worker_id
                and manifest.get("repository")
            )
            if not identity_matches:
                raise ValidationWorkerExecutionError("signed manifest identity does not match queue envelope")
            if sha256_hex(patch_bytes) != manifest.get("patch_sha256"):
                raise ValidationWorkerExecutionError("patch digest differs from signed manifest")
            profile_id = manifest.get("profile_id")
            policy = self.policies.get(profile_id)
            if not isinstance(policy, ValidationPolicy):
                raise ValidationWorkerExecutionError("signed profile is not installed on this worker")

            try:
                extractor = ValidationRepositorySnapshotIntake(
                    provider=_ArchiveOnlyProvider(),
                    allowed_repositories={manifest["repository"]},
                    max_archive_bytes=self.max_archive_bytes,
                    max_workspace_bytes=self.max_workspace_bytes,
                    max_entries=self.max_entries,
                )
                with tempfile.TemporaryDirectory(
                    prefix="omnis-worker-", dir=self.temp_root
                ) as workdir:
                    snapshot_path = extractor.extract_archive_bytes(
                        snapshot_archive, Path(workdir) / "snapshot"
                    )
                    result_document = self.worker.execute(
                        manifest_document=dict(manifest_document),
                        repository_snapshot=str(snapshot_path),
                        patch=patch,
                        policy=policy,
                    )
                    collector_receipt = self.result_submitter.submit(
                        manifest_document=dict(manifest_document),
                        result_document=result_document,
                        tenant_id=message["tenant_id"],
                        job_id=message["job_id"],
                    )
            except ValidationWorkerExecutionError:
                raise
            except Exception as exc:
                raise ValidationWorkerExecutionError(
                    "isolated execution or signed result collection failed"
                ) from exc

            result_payload = result_document.get("payload") if isinstance(result_document, Mapping) else None
            if not isinstance(result_payload, Mapping):
                raise ValidationWorkerExecutionError("worker returned a malformed signed result")
            status = collector_receipt.get("status") if isinstance(collector_receipt, Mapping) else None
            if (
                result_payload.get("attempt_id") != message["attempt_id"]
                or result_payload.get("worker_id") != self.worker.worker_id
                or collector_receipt.get("tenant_id") != message["tenant_id"]
                or collector_receipt.get("job_id") != message["job_id"]
                or collector_receipt.get("attempt_id") != message["attempt_id"]
                or status != result_payload.get("status")
                or status not in {"passed", "failed", "blocked"}
            ):
                raise ValidationWorkerExecutionError("collector receipt does not match signed worker result")
            return {
                "attempt_id": message["attempt_id"],
                "worker_id": self.worker.worker_id,
                "collector_status": status,
            }


def create_validation_worker_execution_router(
    service: ValidationWorkerExecutionService,
    *,
    require_https: bool = True,
):
    """Create an mTLS-protected multipart execution endpoint for one worker."""
    from fastapi import APIRouter, HTTPException, Request
    from starlette.concurrency import run_in_threadpool
    from starlette.datastructures import UploadFile

    if not isinstance(service, ValidationWorkerExecutionService):
        raise ValueError("configured validation worker execution service is required")
    if not isinstance(require_https, bool):
        raise ValueError("require_https must be boolean")
    router = APIRouter()
    max_body = service.max_archive_bytes + service.max_patch_bytes + 64 * 1024

    @router.post("/internal/validation/execute")
    async def execute_validation_dispatch(request: Request):
        if require_https and request.url.scheme != "https":
            raise HTTPException(status_code=400, detail="https_required")
        try:
            service.verify_control_plane_identity(request)
        except WorkerTransportIdentityError as exc:
            raise HTTPException(status_code=401, detail="control_plane_identity_invalid") from exc

        content_length = request.headers.get("content-length")
        if content_length is None:
            raise HTTPException(status_code=411, detail="content_length_required")
        try:
            if int(content_length) < 1 or int(content_length) > max_body:
                raise HTTPException(status_code=413, detail="worker_request_too_large")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="content_length_invalid") from exc
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
            raise HTTPException(status_code=415, detail="multipart_required")

        try:
            form = await request.form()
            expected = {"queue_message", "patch", "snapshot_archive"}
            if set(form.keys()) != expected or any(len(form.getlist(key)) != 1 for key in expected):
                raise ValueError("multipart fields are invalid")
            message_text = form["queue_message"]
            patch = form["patch"]
            upload = form["snapshot_archive"]
            if not isinstance(message_text, str) or len(message_text.encode("utf-8")) > 8192:
                raise ValueError("queue envelope is invalid")
            if not isinstance(patch, str) or len(patch.encode("utf-8")) > service.max_patch_bytes:
                raise ValueError("patch is invalid")
            if not isinstance(upload, UploadFile):
                raise ValueError("snapshot archive upload is required")
            archive = await upload.read(service.max_archive_bytes + 1)
            await upload.close()
            if not archive or len(archive) > service.max_archive_bytes:
                raise ValueError("snapshot archive is invalid")
            queue_message = json.loads(
                message_text,
                object_pairs_hook=lambda pairs: _reject_duplicate_keys(pairs),
            )
            receipt = await run_in_threadpool(
                service.execute,
                queue_message=queue_message,
                patch=patch,
                snapshot_archive=archive,
            )
            return receipt
        except ValidationWorkerExecutionError as exc:
            raise HTTPException(status_code=502, detail="worker_execution_failed") from exc
        except HTTPException:
            raise
        except (ValueError, TypeError, UnicodeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail="worker_request_invalid") from exc

    return router


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result
