"""Real TCP/TLS acceptance for the artifact service and HTTPS worker client.

This test launches the actual FastAPI router in a separate Uvicorn server
thread with a generated, locally trusted TLS certificate. The client uses its
real urllib/SSL transport; no ASGI or HTTP client adapter is substituted.
"""
from __future__ import annotations

import hashlib
import ipaddress
import socket
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
import uvicorn

from omnis.validation_artifact_transfer import ArtifactTransferError
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi import FastAPI

from omnis.validation_artifact_https import HTTPSArtifactTransferBackend
from omnis.validation_artifact_service import (
    ImmutableAttemptArtifactStore,
    create_artifact_transfer_router,
)
from omnis.validation_artifact_transfer import VerifiedArtifactTransfer
from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
from omnis.validation_worker_credentials import (
    WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    WorkerCredentialVerifier,
    issue_worker_credential,
)

WORKER_ID = "worker-real-https-acceptance"


def _write_server_certificate(directory: Path) -> Path:
    """Create a short-lived localhost server certificate trusted only by this test."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "localhost"),
    ])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([
                x509.DNSName("localhost"),
                x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
            ]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(private_key, hashes.SHA256())
    )
    cert_path = directory / "localhost-cert.pem"
    key_path = directory / "localhost-key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    cert_path.chmod(0o600)
    key_path.chmod(0o600)
    return cert_path, key_path


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


class ReceiptAuthorizer:
    def __init__(self, worker_id: str, expected: dict[tuple[str, str], tuple[str, int]]):
        self.worker_id = worker_id
        self.expected = expected
        self.authorization_calls = []
        self.receipt_calls = []

    def authorize(self, *, worker_id: str, attempt_id: str) -> bool:
        self.authorization_calls.append((worker_id, attempt_id))
        return worker_id == self.worker_id and any(
            key[0] == attempt_id for key in self.expected
        )

    def verify_receipt(
        self, *, worker_id: str, attempt_id: str, artifact_name: str,
        sha256: str, size_bytes: int,
    ) -> bool:
        self.receipt_calls.append((worker_id, attempt_id, artifact_name, sha256, size_bytes))
        return (
            worker_id == self.worker_id
            and self.expected.get((attempt_id, artifact_name)) == (sha256, size_bytes)
        )


@pytest.fixture
def live_https_artifact_service(tmp_path, monkeypatch):
    cert_path, key_path = _write_server_certificate(tmp_path)
    # urllib's real SSLContext reads SSL_CERT_FILE when it is constructed.
    monkeypatch.setenv("SSL_CERT_FILE", str(cert_path))
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    monkeypatch.setenv("no_proxy", "localhost,127.0.0.1")

    worker_key = ed25519.Ed25519PrivateKey.generate()
    public_key = public_key_bytes(worker_key)
    key_id = key_id_for_public_key(public_key)
    verifier = WorkerCredentialVerifier(
        trusted_public_keys={key_id: public_key},
        trusted_worker_ids={key_id: WORKER_ID},
        audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    )
    attempt_id = str(uuid4())
    payloads = {
        "snapshot.tar": b"real TLS snapshot archive payload",
        "patch.diff": b"diff --git a/file b/file\n+real TLS patch\n",
    }
    expected = {
        (attempt_id, name): (hashlib.sha256(data).hexdigest(), len(data))
        for name, data in payloads.items()
    }
    authorizer = ReceiptAuthorizer(WORKER_ID, expected)
    app = FastAPI()
    app.include_router(
        create_artifact_transfer_router(
            verifier=verifier,
            authorizer=authorizer,
            store=ImmutableAttemptArtifactStore(tmp_path / "private-object-store"),
            require_https=True,
        ),
        prefix="/v1",
    )

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="critical",
        access_log=False,
        lifespan="off",
        ssl_certfile=str(cert_path),
        ssl_keyfile=str(key_path),
    ))
    thread = threading.Thread(target=server.run, name="omnis-artifact-https-test", daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.02)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=3)
        pytest.fail("real HTTPS artifact service did not start")

    token = issue_worker_credential(
        worker_id=WORKER_ID,
        attempt_id=attempt_id,
        private_key=worker_key,
        audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    )
    backend = HTTPSArtifactTransferBackend(
        f"https://localhost:{port}",
        timeout_seconds=5,
        max_bytes=1024 * 1024,
    )
    try:
        yield attempt_id, token, payloads, authorizer, VerifiedArtifactTransfer(
            backend, max_bytes=1024 * 1024
        )
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        if thread.is_alive():
            pytest.fail("real HTTPS artifact service did not shut down cleanly")


def test_real_https_upload_download_for_both_signed_artifacts(live_https_artifact_service):
    attempt_id, token, payloads, authorizer, transfer = live_https_artifact_service

    for artifact_name, content in payloads.items():
        digest = hashlib.sha256(content).hexdigest()
        receipt = transfer.upload(
            attempt_id=attempt_id,
            artifact_name=artifact_name,
            content=content,
            bearer_token=token,
            expected_sha256=digest,
        )
        assert receipt.attempt_id == attempt_id
        assert receipt.artifact_name == artifact_name
        assert receipt.sha256 == digest
        assert receipt.size_bytes == len(content)

    for artifact_name, content in payloads.items():
        digest = hashlib.sha256(content).hexdigest()
        assert transfer.download(
            attempt_id=attempt_id,
            artifact_name=artifact_name,
            bearer_token=token,
            expected_sha256=digest,
        ) == content

    assert authorizer.authorization_calls == [
        (WORKER_ID, attempt_id),
        (WORKER_ID, attempt_id),
        (WORKER_ID, attempt_id),
        (WORKER_ID, attempt_id),
    ]
    assert len(authorizer.receipt_calls) == 2


def test_real_https_download_rejects_wrong_signed_manifest_digest(live_https_artifact_service):
    attempt_id, token, payloads, _authorizer, transfer = live_https_artifact_service
    content = payloads["patch.diff"]
    transfer.upload(
        attempt_id=attempt_id,
        artifact_name="patch.diff",
        content=content,
        bearer_token=token,
        expected_sha256=hashlib.sha256(content).hexdigest(),
    )
    with pytest.raises(ArtifactTransferError, match="manifest"):
        transfer.download(
            attempt_id=attempt_id,
            artifact_name="patch.diff",
            bearer_token=token,
            expected_sha256="f" * 64,
        )


def test_real_https_download_denies_another_attempt(live_https_artifact_service):
    attempt_id, token, _payloads, _authorizer, transfer = live_https_artifact_service
    with pytest.raises(ArtifactTransferError, match="backend download failed"):
        transfer.download(
            attempt_id=str(uuid4()),
            artifact_name="snapshot.tar",
            bearer_token=token,
            expected_sha256="a" * 64,
        )
