from __future__ import annotations

import hashlib
import json
import ssl
from urllib.error import HTTPError
from uuid import uuid4

import pytest

import omnis.validation_artifact_https as transport
from omnis.validation_artifact_transfer import (
    ArtifactTransferError,
    ArtifactTransferReceipt,
    VerifiedArtifactTransfer,
)


class Response:
    def __init__(self, body: bytes, headers: dict[str, str], status: int):
        self.body = body
        self.headers = headers
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit: int) -> bytes:
        return self.body[:limit]


class Opener:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


def backend(monkeypatch, *responses, max_bytes=1024):
    opener = Opener(*responses)
    handlers = []

    def build(*items):
        handlers.extend(items)
        return opener

    monkeypatch.setattr(transport, "build_opener", build)
    client = transport.HTTPSArtifactTransferBackend(
        "https://artifacts.example.internal/control", timeout_seconds=9,
        max_bytes=max_bytes,
    )
    return client, opener, handlers


def receipt_payload(attempt, name, content):
    return {
        "attempt_id": attempt,
        "artifact_name": name,
        "sha256": hashlib.sha256(content).hexdigest(),
        "size_bytes": len(content),
    }


def test_https_put_sends_attempt_bound_raw_bytes_and_validates_receipt(monkeypatch):
    attempt = str(uuid4())
    content = b"staged patch bytes"
    payload = receipt_payload(attempt, "patch.diff", content)
    body = json.dumps(payload, separators=(",", ":")).encode()
    response = Response(body, {
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
    }, 201)
    client, opener, handlers = backend(monkeypatch, response)

    result = VerifiedArtifactTransfer(client).upload(
        attempt_id=attempt, artifact_name="patch.diff", content=content,
        bearer_token="short-lived-token", expected_sha256=payload["sha256"],
    )

    assert result == ArtifactTransferReceipt(**payload)
    request, timeout = opener.requests[0]
    assert request.get_method() == "PUT"
    assert request.full_url == (
        f"https://artifacts.example.internal/control/v1/attempts/{attempt}/artifacts/patch.diff"
    )
    assert request.data == content
    assert request.get_header("Authorization") == "Bearer short-lived-token"
    assert request.get_header("Content-type") == "application/octet-stream"
    assert request.get_header("X-omnis-artifact-sha256") == payload["sha256"]
    assert timeout == 9
    assert len(handlers) == 2
    assert isinstance(handlers[0], transport._NoRedirectHandler)
    assert handlers[1]._context.verify_mode == ssl.CERT_REQUIRED
    assert handlers[1]._context.check_hostname is True


def test_https_get_returns_metadata_and_bytes_for_verified_wrapper(monkeypatch):
    attempt = str(uuid4())
    content = b"snapshot archive"
    payload = receipt_payload(attempt, "snapshot.tar", content)
    response = Response(content, {
        "Content-Length": str(len(content)),
        "Content-Type": "application/octet-stream",
        "X-OMNIS-Attempt-ID": attempt,
        "X-OMNIS-Artifact-Name": "snapshot.tar",
        "X-OMNIS-Artifact-SHA256": payload["sha256"],
        "X-OMNIS-Artifact-Size": str(len(content)),
    }, 200)
    client, opener, _ = backend(monkeypatch, response)

    result = VerifiedArtifactTransfer(client).download(
        attempt_id=attempt, artifact_name="snapshot.tar",
        bearer_token="short-lived-token", expected_sha256=payload["sha256"],
    )

    assert result == content
    request, _ = opener.requests[0]
    assert request.get_method() == "GET"
    assert request.get_header("Authorization") == "Bearer short-lived-token"
    assert request.get_header("Accept") == "application/octet-stream"


@pytest.mark.parametrize("url", [
    "http://artifacts.example",
    "https:///missing-host",
    "https://user:secret@artifacts.example",
    "https://artifacts.example/path?token=x",
    "https://artifacts.example/path#fragment",
    "https://artifacts.example/a/../b",
    "https://artifacts.example:bad",
])
def test_https_backend_rejects_unsafe_base_urls(monkeypatch, url):
    monkeypatch.setattr(transport, "build_opener", lambda *args: pytest.fail("opener must not be built"))
    with pytest.raises(ValueError, match="HTTPS|malformed|clean"):
        transport.HTTPSArtifactTransferBackend(url)


@pytest.mark.parametrize("field,value", [
    ("attempt_id", "not-a-uuid"),
    ("artifact_name", "../secret"),
    ("bearer_token", "token with spaces"),
])
def test_put_rejects_invalid_identity_or_token_before_network(monkeypatch, field, value):
    client, opener, _ = backend(monkeypatch)
    values = {
        "attempt_id": str(uuid4()),
        "artifact_name": "patch.diff",
        "content": b"x",
        "sha256": hashlib.sha256(b"x").hexdigest(),
        "bearer_token": "short-lived-token",
    }
    values[field] = value
    with pytest.raises(ArtifactTransferError):
        client.put(**values)
    assert opener.requests == []


def test_redirect_response_is_rejected_without_following_target(monkeypatch):
    attempt = str(uuid4())
    error = HTTPError(
        "https://artifacts.example.internal", 307, "redirect to attacker",
        {}, None,
    )
    client, opener, _ = backend(monkeypatch, error)

    with pytest.raises(ArtifactTransferError, match="HTTP outcome"):
        client.put(
            attempt_id=attempt, artifact_name="patch.diff", content=b"x",
            sha256=hashlib.sha256(b"x").hexdigest(), bearer_token="short-lived-token",
        )
    assert len(opener.requests) == 1


def test_download_rejects_oversized_or_compressed_responses(monkeypatch):
    attempt = str(uuid4())
    oversized, opener, _ = backend(
        monkeypatch,
        Response(b"12345", {"Content-Length": "5"}, 200),
        max_bytes=4,
    )
    with pytest.raises(ArtifactTransferError, match="configured limit"):
        oversized.get(attempt_id=attempt, artifact_name="patch.diff", bearer_token="token")
    assert len(opener.requests) == 1

    compressed, opener, _ = backend(
        monkeypatch,
        Response(b"x", {"Content-Length": "1", "Content-Encoding": "gzip"}, 200),
    )
    with pytest.raises(ArtifactTransferError, match="content encoding"):
        compressed.get(attempt_id=attempt, artifact_name="patch.diff", bearer_token="token")
    assert len(opener.requests) == 1


def test_upload_rejects_duplicate_or_malformed_receipt_json(monkeypatch):
    attempt = str(uuid4())
    content = b"x"
    body = (
        '{"attempt_id":"' + attempt + '","attempt_id":"' + attempt
        + '","artifact_name":"patch.diff","sha256":"'
        + hashlib.sha256(content).hexdigest() + '","size_bytes":1}'
    ).encode()
    client, _, _ = backend(monkeypatch, Response(body, {
        "Content-Type": "application/json", "Content-Length": str(len(body)),
    }, 201))
    with pytest.raises(ArtifactTransferError, match="invalid upload receipt"):
        client.put(
            attempt_id=attempt, artifact_name="patch.diff", content=content,
            sha256=hashlib.sha256(content).hexdigest(), bearer_token="token",
        )


def test_download_rejects_receipt_size_mismatch(monkeypatch):
    attempt = str(uuid4())
    client, _, _ = backend(monkeypatch, Response(b"abc", {
        "Content-Length": "3",
        "Content-Type": "application/octet-stream",
        "X-OMNIS-Attempt-ID": attempt,
        "X-OMNIS-Artifact-Name": "patch.diff",
        "X-OMNIS-Artifact-SHA256": hashlib.sha256(b"abc").hexdigest(),
        "X-OMNIS-Artifact-Size": "4",
    }, 200))
    with pytest.raises(ArtifactTransferError, match="size does not match"):
        client.get(attempt_id=attempt, artifact_name="patch.diff", bearer_token="token")


def test_download_rejects_non_binary_content_type(monkeypatch):
    attempt = str(uuid4())
    client, _, _ = backend(monkeypatch, Response(b"x", {
        "Content-Length": "1",
        "Content-Type": "text/plain",
        "X-OMNIS-Attempt-ID": attempt,
        "X-OMNIS-Artifact-Name": "patch.diff",
        "X-OMNIS-Artifact-SHA256": hashlib.sha256(b"x").hexdigest(),
        "X-OMNIS-Artifact-Size": "1",
    }, 200))
    with pytest.raises(ArtifactTransferError, match="content type"):
        client.get(attempt_id=attempt, artifact_name="patch.diff", bearer_token="token")


def test_https_client_and_service_router_share_one_authenticated_contract(monkeypatch, tmp_path):
    """Exercise the real client wrapper against the real FastAPI router."""
    from urllib.parse import urlsplit

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from omnis.validation_artifact_service import (
        ImmutableAttemptArtifactStore,
        create_artifact_transfer_router,
    )
    from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
    from omnis.validation_worker_credentials import (
        WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
        WorkerCredentialVerifier,
        issue_worker_credential,
    )

    worker_id = "worker-contract-test"
    signing_key = Ed25519PrivateKey.generate()
    public_key = public_key_bytes(signing_key)
    key_id = key_id_for_public_key(public_key)
    verifier = WorkerCredentialVerifier(
        trusted_public_keys={key_id: public_key},
        trusted_worker_ids={key_id: worker_id},
        audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    )

    class Authorizer:
        def __init__(self):
            self.calls = []

        def authorize(self, *, worker_id, attempt_id):
            self.calls.append((worker_id, attempt_id))
            return worker_id == "worker-contract-test"

    authorizer = Authorizer()
    app = FastAPI()
    app.include_router(
        create_artifact_transfer_router(
            verifier=verifier,
            authorizer=authorizer,
            store=ImmutableAttemptArtifactStore(tmp_path / "private-artifacts"),
            require_https=False,  # TestClient is in-process HTTP; client still validates HTTPS URL.
        ),
        prefix="/v1",
    )
    service_client = TestClient(app)

    class CaseInsensitiveHeaders(dict):
        def get(self, key, default=None):
            wanted = key.casefold()
            for name, value in self.items():
                if name.casefold() == wanted:
                    return value
            return default

        def __getitem__(self, key):
            wanted = key.casefold()
            for name, value in self.items():
                if name.casefold() == wanted:
                    return value
            raise KeyError(key)

    class ASGIOpener:
        def open(self, request, timeout):
            parsed = urlsplit(request.full_url)
            response = service_client.request(
                request.get_method(),
                parsed.path,
                content=request.data,
                headers=dict(request.header_items()),
            )
            return Response(
                response.content,
                CaseInsensitiveHeaders(response.headers),
                response.status_code,
            )

    monkeypatch.setattr(
        transport,
        "build_opener",
        lambda *_handlers: ASGIOpener(),
    )
    http_backend = transport.HTTPSArtifactTransferBackend(
        "https://artifact-contract.invalid", max_bytes=1024
    )
    transfer = VerifiedArtifactTransfer(http_backend)

    attempt = str(uuid4())
    token = issue_worker_credential(
        worker_id=worker_id,
        attempt_id=attempt,
        private_key=signing_key,
        audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    )
    content = b"cross-component artifact payload"
    digest = hashlib.sha256(content).hexdigest()

    receipt = transfer.upload(
        attempt_id=attempt,
        artifact_name="patch.diff",
        content=content,
        bearer_token=token,
        expected_sha256=digest,
    )
    assert receipt == ArtifactTransferReceipt(
        attempt_id=attempt,
        artifact_name="patch.diff",
        sha256=digest,
        size_bytes=len(content),
    )
    assert transfer.download(
        attempt_id=attempt,
        artifact_name="patch.diff",
        bearer_token=token,
        expected_sha256=digest,
    ) == content
    assert authorizer.calls == [(worker_id, attempt), (worker_id, attempt)]
