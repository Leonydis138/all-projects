"""Bounded HTTPS clients for worker-side dispatch claim and result submission."""
from __future__ import annotations

import json
import ssl
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

import httpx

from .validation_dispatch_publisher import parse_validation_dispatch_message


_MAX_RESPONSE_BYTES = 1_048_576


class WorkerControlPlaneClientError(RuntimeError):
    """The worker could not complete an authenticated control-plane exchange."""


class RotatingFileCredentialProvider:
    """Read a short-lived bearer credential from a mounted secret file per call."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("worker credential file must be a regular non-symlink file")
        if self.path.stat().st_mode & 0o077:
            raise ValueError("worker credential file must not be readable by group or others")

    def __call__(self) -> str:
        try:
            token = self.path.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError) as exc:
            raise WorkerControlPlaneClientError("worker credential file is unavailable") from exc
        if not token or len(token) > 8192 or any(char.isspace() for char in token):
            raise WorkerControlPlaneClientError("worker credential file contains an invalid token")
        return token


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


class _WorkerControlPlaneHTTPClient:
    def __init__(
        self,
        *,
        endpoint: str,
        credential_provider: Callable[[], str] | str,
        ca_bundle: str,
        client_certificate: str,
        client_private_key: str,
        timeout_seconds: int = 30,
        client: httpx.Client | None = None,
    ) -> None:
        parsed = urlsplit(endpoint) if isinstance(endpoint, str) else None
        if (
            parsed is None or parsed.scheme != "https" or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment
        ):
            raise ValueError("control-plane endpoint must be an HTTPS URL without credentials or query")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 180:
            raise ValueError("control-plane timeout must be between 1 and 180 seconds")
        if isinstance(credential_provider, str):
            token_value = credential_provider
            self.credential_provider = lambda: token_value
        elif callable(credential_provider):
            self.credential_provider = credential_provider
        else:
            raise ValueError("a worker credential provider is required")
        self.endpoint = endpoint
        self._owns_client = client is None
        if client is not None:
            self._client = client
        else:
            context = ssl.create_default_context(cafile=ca_bundle)
            context.check_hostname = True
            context.verify_mode = ssl.CERT_REQUIRED
            context.load_cert_chain(
                certfile=client_certificate, keyfile=client_private_key
            )
            self._client = httpx.Client(
                verify=context,
                follow_redirects=False,
                trust_env=False,
                timeout=httpx.Timeout(
                    connect=10.0, read=float(timeout_seconds),
                    write=float(timeout_seconds), pool=10.0,
                ),
            )

    def _post(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        token = self.credential_provider()
        if (
            not isinstance(token, str) or not token or len(token) > 8192
            or any(char.isspace() for char in token)
        ):
            raise WorkerControlPlaneClientError("worker credential provider returned an invalid token")
        body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        try:
            with self._client.stream(
                "POST",
                self.endpoint,
                content=body,
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            ) as response:
                if response.status_code != 200:
                    raise WorkerControlPlaneClientError(
                        f"control-plane endpoint returned HTTP {response.status_code}"
                    )
                received = bytearray()
                for chunk in response.iter_bytes():
                    received.extend(chunk)
                    if len(received) > _MAX_RESPONSE_BYTES:
                        raise WorkerControlPlaneClientError("control-plane response exceeds the size limit")
        except httpx.HTTPError as exc:
            raise WorkerControlPlaneClientError("authenticated control-plane request failed") from exc
        try:
            value = json.loads(bytes(received), object_pairs_hook=_unique_object)
        except (ValueError, UnicodeError, TypeError) as exc:
            raise WorkerControlPlaneClientError("control-plane response is malformed") from exc
        if not isinstance(value, dict):
            raise WorkerControlPlaneClientError("control-plane response must be an object")
        return value

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


class HTTPValidationDispatchClaimClient(_WorkerControlPlaneHTTPClient):
    """Use the worker-only claim credential to claim one exact queue envelope."""

    def claim(self, queue_message: Mapping[str, str]) -> dict[str, Any]:
        try:
            message = parse_validation_dispatch_message(queue_message).to_dict()
        except Exception as exc:
            raise WorkerControlPlaneClientError("queue message is invalid") from exc
        response = self._post(message)
        manifest = response.get("signed_manifest")
        if (
            response.get("tenant_id") != message["tenant_id"]
            or response.get("job_id") != message["job_id"]
            or response.get("attempt_id") != message["attempt_id"]
            or response.get("worker_id") != message["worker_id"]
            or str(response.get("manifest_sha256", "")).strip() != message["manifest_sha256"]
            or response.get("state") != "running"
            or not isinstance(manifest, dict)
        ):
            raise WorkerControlPlaneClientError("claim response does not match the requested dispatch")
        return response


class HTTPValidationResultSubmitter(_WorkerControlPlaneHTTPClient):
    """Submit a signed worker result; the remote collector remains authoritative."""

    def submit(
        self,
        *,
        manifest_document: Mapping[str, Any],
        result_document: Mapping[str, Any],
        tenant_id: str,
        job_id: str,
    ) -> dict[str, Any]:
        if not isinstance(manifest_document, Mapping) or not isinstance(result_document, Mapping):
            raise ValueError("signed manifest and result documents are required")
        result_payload = result_document.get("payload")
        if not isinstance(result_payload, Mapping):
            raise ValueError("signed result payload is required")
        attempt_id = result_payload.get("attempt_id")
        payload = {
            "schema": "omnis-validation-result-submission-v1",
            "tenant_id": tenant_id,
            "job_id": job_id,
            "manifest_document": dict(manifest_document),
            "result_document": dict(result_document),
        }
        response = self._post(payload)
        if (
            response.get("attempt_id") != attempt_id
            or response.get("tenant_id") != tenant_id
            or response.get("job_id") != job_id
            or response.get("status") not in {"passed", "failed", "blocked"}
        ):
            raise WorkerControlPlaneClientError("collector receipt does not match the signed result")
        return response
