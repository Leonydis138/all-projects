"""Tests for mTLS identity pinning and remote signed-worker execution orchestration."""
from __future__ import annotations

import hashlib
import io
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID

from omnis.signed_validation_worker import command_vector_sha256
from omnis.validation_dispatch_publisher import MESSAGE_SCHEMA
from omnis.validation_protocol import (
    MANIFEST_SCHEMA,
    canonical_json,
    key_id_for_public_key,
    public_key_bytes,
    sha256_hex,
    sign_document,
)
from omnis.validation_worker import DockerValidationRunner, ValidationPolicy
from omnis.validation_worker_service import (
    ASGIMTLSClientCertificateVerifier,
    ValidationWorkerExecutionError,
    ValidationWorkerExecutionService,
    WorkerTransportIdentityError,
)


TENANT = "00000000-0000-4000-8000-000000000001"
JOB = "00000000-0000-4000-8000-000000000003"
ATTEMPT = "00000000-0000-4000-8000-000000000004"
WORKER = "worker-vm-17"
PATCH = "diff --git a/app.py b/app.py\n"


def make_manifest(snapshot: Path, key: Ed25519PrivateKey, policy: ValidationPolicy):
    source_digest = DockerValidationRunner._snapshot_digest(snapshot)
    patch_digest = hashlib.sha256(PATCH.encode("utf-8")).hexdigest()
    image_digest = policy.image.rsplit("@", 1)[1]
    now = datetime.now(timezone.utc)
    payload = {
        "schema": MANIFEST_SCHEMA,
        "attempt_id": ATTEMPT,
        "tenant_id": TENANT,
        "job_id": JOB,
        "proposal_sha256": "c" * 64,
        "patch_sha256": patch_digest,
        "repository": "owner/repo",
        "base_commit_sha": "b" * 40,
        "source_tree_sha256": source_digest,
        "profile_id": policy.policy_id,
        "profile_version": "v1",
        "image_digest": image_digest,
        "command_sha256": command_vector_sha256(policy),
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=5)).isoformat(),
        "audience": WORKER,
        "nonce": "n" * 32,
    }
    document = sign_document(payload, key, purpose="omnis-validation-manifest")
    return document, payload


def make_archive(snapshot: Path) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        root = tarfile.TarInfo("snapshot/")
        root.type = tarfile.DIRTYPE
        root.mode = 0o700
        archive.addfile(root)
        for path in sorted(snapshot.rglob("*")):
            relative = path.relative_to(snapshot).as_posix()
            info = path.stat()
            if path.is_dir():
                item = tarfile.TarInfo("snapshot/" + relative + "/")
                item.type = tarfile.DIRTYPE
                item.mode = 0o700
                archive.addfile(item)
            else:
                item = tarfile.TarInfo("snapshot/" + relative)
                item.type = tarfile.REGTYPE
                item.size = info.st_size
                item.mode = info.st_mode & 0o777
                with path.open("rb") as stream:
                    archive.addfile(item, stream)
    return buffer.getvalue()


class ClaimClient:
    def __init__(self, manifest, payload):
        self.manifest = manifest
        self.payload = payload
        self.calls = []

    def claim(self, message):
        self.calls.append(message)
        return {
            "tenant_id": self.payload["tenant_id"],
            "job_id": self.payload["job_id"],
            "attempt_id": self.payload["attempt_id"],
            "worker_id": self.payload["audience"],
            "manifest_sha256": sha256_hex(canonical_json(self.manifest)),
            "state": "running",
            "signed_manifest": self.manifest,
        }


class ResultSubmitter:
    def __init__(self, status="passed", attempt_id=ATTEMPT):
        self.status = status
        self.attempt_id = attempt_id
        self.calls = []

    def submit(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "tenant_id": kwargs["tenant_id"],
            "job_id": kwargs["job_id"],
            "attempt_id": self.attempt_id,
            "status": self.status,
        }


class FakeWorker:
    def __init__(self, keyring, profiles, policy):
        self.worker_id = WORKER
        self.expected_audience = WORKER
        self.trusted_scheduler_keys = keyring
        self.allowed_profiles = profiles
        self.policy = policy
        self.calls = []

    def execute(self, *, manifest_document, repository_snapshot, patch, policy):
        self.calls.append((manifest_document, repository_snapshot, patch, policy))
        assert DockerValidationRunner._snapshot_digest(Path(repository_snapshot)) == (
            manifest_document["payload"]["source_tree_sha256"]
        )
        assert policy is self.policy
        return {
            "payload": {
                "attempt_id": ATTEMPT,
                "worker_id": WORKER,
                "status": "passed",
            },
            "signature": "test-only",
        }


class IdentityVerifier:
    def __init__(self, identity="control-plane-consumer-1"):
        self.identity = identity

    def verify(self, request):
        return self.identity


def build_service(tmp_path, *, result_submitter=None, identity="control-plane-consumer-1"):
    snapshot = tmp_path / "source"
    snapshot.mkdir()
    source = snapshot / "app.py"
    source.write_text("print('safe')\n", encoding="utf-8")
    source.chmod(0o600)
    policy = ValidationPolicy(
        policy_id="python-ci",
        image="ghcr.io/example/python@sha256:" + "d" * 64,
        commands=(("python", "-m", "compileall", "."),),
    )
    private_key = Ed25519PrivateKey.generate()
    public_key = public_key_bytes(private_key)
    keyring = {key_id_for_public_key(public_key): public_key}
    profile = {
        "profile_version": "v1",
        "image_digest": "sha256:" + "d" * 64,
        "command_sha256": command_vector_sha256(policy),
    }
    manifest, payload = make_manifest(snapshot, private_key, policy)
    worker = FakeWorker(keyring, {"python-ci": profile}, policy)
    claim = ClaimClient(manifest, payload)
    submitter = result_submitter or ResultSubmitter()
    service = ValidationWorkerExecutionService(
        worker=worker,
        claim_client=claim,
        result_submitter=submitter,
        policies={"python-ci": policy},
        identity_verifier=IdentityVerifier(identity),
        allowed_control_plane_identities={"control-plane-consumer-1"},
        temp_root=tmp_path / "worker-temp",
    )
    message = {
        "schema": MESSAGE_SCHEMA,
        "tenant_id": TENANT,
        "job_id": JOB,
        "attempt_id": ATTEMPT,
        "worker_id": WORKER,
        "manifest_sha256": sha256_hex(canonical_json(manifest)),
    }
    return service, message, make_archive(snapshot), claim, worker, submitter


def test_worker_service_claims_verifies_executes_and_submits_signed_result(tmp_path):
    service, message, archive, claim, worker, submitter = build_service(tmp_path)
    identity = service.verify_control_plane_identity(object())
    receipt = service.execute(queue_message=message, patch=PATCH, snapshot_archive=archive)
    assert identity == "control-plane-consumer-1"
    assert claim.calls == [message]
    assert len(worker.calls) == 1
    assert submitter.calls[0]["tenant_id"] == TENANT
    assert receipt == {
        "attempt_id": ATTEMPT,
        "worker_id": WORKER,
        "collector_status": "passed",
    }


def test_worker_service_rejects_wrong_worker_before_claim(tmp_path):
    service, message, archive, claim, worker, submitter = build_service(tmp_path)
    message["worker_id"] = "worker-other"
    with pytest.raises(ValidationWorkerExecutionError, match="another worker"):
        service.execute(queue_message=message, patch=PATCH, snapshot_archive=archive)
    assert claim.calls == []
    assert worker.calls == []


def test_worker_service_rejects_manifest_digest_mismatch(tmp_path):
    service, message, archive, claim, worker, submitter = build_service(tmp_path)
    message["manifest_sha256"] = "f" * 64
    with pytest.raises(ValidationWorkerExecutionError, match="manifest digest"):
        service.execute(queue_message=message, patch=PATCH, snapshot_archive=archive)
    assert worker.calls == []
    assert submitter.calls == []


def test_worker_service_rejects_patch_mismatch_before_execution(tmp_path):
    service, message, archive, claim, worker, submitter = build_service(tmp_path)
    with pytest.raises(ValidationWorkerExecutionError, match="patch digest"):
        service.execute(queue_message=message, patch=PATCH + "# changed\n", snapshot_archive=archive)
    assert worker.calls == []
    assert submitter.calls == []


def test_worker_service_rejects_collector_receipt_mismatch(tmp_path):
    submitter = ResultSubmitter(status="failed", attempt_id="00000000-0000-4000-8000-000000000099")
    service, message, archive, claim, worker, _ = build_service(tmp_path, result_submitter=submitter)
    with pytest.raises(ValidationWorkerExecutionError, match="collector receipt"):
        service.execute(queue_message=message, patch=PATCH, snapshot_archive=archive)
    assert len(worker.calls) == 1


def test_worker_service_rejects_untrusted_control_plane_identity(tmp_path):
    service, message, archive, claim, worker, submitter = build_service(
        tmp_path, identity="untrusted-client"
    )
    with pytest.raises(WorkerTransportIdentityError, match="not authorized"):
        service.verify_control_plane_identity(object())
    assert claim.calls == []


def test_asgi_mtls_verifier_pins_leaf_certificate_fingerprint():
    key = Ed25519PrivateKey.generate()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "omnis-control-plane")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, algorithm=None)
    )
    pem = certificate.public_bytes(serialization.Encoding.PEM)
    fingerprint = certificate.fingerprint(hashes.SHA256()).hex()
    verifier = ASGIMTLSClientCertificateVerifier({
        fingerprint: "control-plane-consumer-1"
    })
    request = SimpleNamespace(scope={
        "extensions": {"tls": {"client_cert": pem}}
    })
    assert verifier.verify(request) == "control-plane-consumer-1"


def test_asgi_mtls_verifier_fails_closed_without_pinned_certificate():
    verifier = ASGIMTLSClientCertificateVerifier({
        "a" * 64: "control-plane-consumer-1"
    })
    request = SimpleNamespace(scope={"extensions": {"tls": {}}})
    with pytest.raises(WorkerTransportIdentityError):
        verifier.verify(request)
