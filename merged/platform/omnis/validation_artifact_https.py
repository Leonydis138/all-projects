"""Authenticated HTTPS transport for attempt-bound validation artifacts.

This client implements the transport side of the artifact-transfer protocol.
The remote service must authenticate the short-lived bearer token, bind it to
the attempt, and enforce the documented endpoint/receipt contract.
"""
from __future__ import annotations

import http.client
import json
import re
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener

from .validation_artifact_transfer import ArtifactTransferError, ArtifactTransferReceipt

_MAX_ARTIFACT_BYTES = 128 * 1024 * 1024
_MAX_RECEIPT_BYTES = 16 * 1024
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class _NoRedirectHandler(HTTPRedirectHandler):
    """Do not forward bearer credentials or artifact bodies to redirect targets."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HTTPSArtifactTransferBackend:
    """Bounded HTTPS client implementing ArtifactTransferBackend.

    Endpoint contract:
      PUT /v1/attempts/{attempt_id}/artifacts/{artifact_name}
        Request body: raw bytes; X-OMNIS-Artifact-SHA256: lowercase SHA-256.
        Response: JSON receipt with attempt_id, artifact_name, sha256,
        and size_bytes.

      GET /v1/attempts/{attempt_id}/artifacts/{artifact_name}
        Response body: raw bytes; X-OMNIS-Attempt-ID, X-OMNIS-Artifact-Name,
        X-OMNIS-Artifact-SHA256, and X-OMNIS-Artifact-Size headers.

    Redirects are rejected. TLS uses the platform trust store with hostname
    verification. The service must independently enforce token audience,
    attempt binding, tenant authorization, and object immutability.
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: int = 15,
        max_bytes: int = _MAX_ARTIFACT_BYTES,
    ) -> None:
        self.base_url = self._validate_base_url(base_url)
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, int)
            or not 1 <= timeout_seconds <= 60
        ):
            raise ValueError("timeout_seconds must be between 1 and 60")
        if (
            isinstance(max_bytes, bool)
            or not isinstance(max_bytes, int)
            or not 1 <= max_bytes <= _MAX_ARTIFACT_BYTES
        ):
            raise ValueError("max_bytes must be between 1 byte and 128 MiB")
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self._opener = build_opener(
            _NoRedirectHandler(),
            HTTPSHandler(context=ssl.create_default_context()),
        )

    @staticmethod
    def _validate_base_url(value: str) -> str:
        if (
            not isinstance(value, str)
            or not value
            or len(value) > 2048
            or any(ord(char) <= 32 or ord(char) == 127 for char in value)
            or "?" in value
            or "#" in value
            or "\\" in value
        ):
            raise ValueError("artifact base_url must be a clean HTTPS origin or path")
        try:
            parsed = urlsplit(value)
            _ = parsed.port
        except ValueError as exc:
            raise ValueError("artifact base_url is malformed") from exc
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or any(part in {".", ".."} for part in parsed.path.split("/"))
        ):
            raise ValueError("artifact base_url must use HTTPS without credentials, query, or fragment")
        return value.rstrip("/")

    @staticmethod
    def _validate_identity(attempt_id: str, artifact_name: str) -> None:
        from uuid import UUID

        try:
            if str(UUID(attempt_id)) != attempt_id:
                raise ValueError
        except (TypeError, ValueError, AttributeError):
            raise ArtifactTransferError("attempt_id must be a canonical UUID") from None
        if not isinstance(artifact_name, str) or artifact_name not in {"snapshot.tar", "patch.diff"}:
            raise ArtifactTransferError("artifact_name is not an allowed artifact")

    @staticmethod
    def _validate_token(token: str) -> str:
        if (
            not isinstance(token, str)
            or not token
            or len(token) > 8192
            or not token.isascii()
            or any(char.isspace() or ord(char) < 33 or ord(char) > 126 for char in token)
        ):
            raise ArtifactTransferError("short-lived transfer credential is malformed")
        return token

    def _url(self, attempt_id: str, artifact_name: str) -> str:
        return (
            self.base_url
            + "/v1/attempts/"
            + quote(attempt_id, safe="")
            + "/artifacts/"
            + quote(artifact_name, safe="")
        )

    def _request(self, request: Request, *, expected_status: int, max_response_bytes: int):
        try:
            with self._opener.open(request, timeout=self.timeout_seconds) as response:
                if getattr(response, "status", None) != expected_status:
                    raise ArtifactTransferError("artifact service returned an unexpected HTTP status")
                headers = response.headers
                encoding = headers.get("Content-Encoding", "identity").strip().lower()
                if encoding not in {"", "identity"}:
                    raise ArtifactTransferError("artifact service returned an unsupported content encoding")
                length_header = headers.get("Content-Length")
                expected_length = None
                if length_header is not None:
                    if not re.fullmatch(r"[0-9]{1,12}", length_header.strip()):
                        raise ArtifactTransferError("artifact service returned an invalid content length")
                    expected_length = int(length_header)
                    if expected_length > max_response_bytes:
                        raise ArtifactTransferError("artifact service response exceeds configured limit")
                raw = response.read(max_response_bytes + 1)
                if len(raw) > max_response_bytes:
                    raise ArtifactTransferError("artifact service response exceeds configured limit")
                if expected_length is not None and len(raw) != expected_length:
                    raise ArtifactTransferError("artifact service response length does not match its header")
                return raw, headers
        except ArtifactTransferError:
            raise
        except HTTPError:
            raise ArtifactTransferError("artifact service HTTP outcome was not accepted") from None
        except (URLError, TimeoutError, OSError, http.client.HTTPException):
            raise ArtifactTransferError("artifact service transport outcome is unknown") from None

    @staticmethod
    def _receipt_json(raw: bytes) -> ArtifactTransferReceipt:
        def reject_duplicates(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate JSON key")
                result[key] = value
            return result

        try:
            payload = json.loads(raw, object_pairs_hook=reject_duplicates)
            if not isinstance(payload, dict) or set(payload) != {
                "attempt_id", "artifact_name", "sha256", "size_bytes"
            }:
                raise ValueError("receipt fields")
            return ArtifactTransferReceipt(**payload)
        except (TypeError, ValueError, UnicodeError):
            raise ArtifactTransferError("artifact service returned an invalid upload receipt") from None

    def put(self, *, attempt_id: str, artifact_name: str, content: bytes,
            sha256: str, bearer_token: str) -> ArtifactTransferReceipt:
        self._validate_identity(attempt_id, artifact_name)
        token = self._validate_token(bearer_token)
        if (
            not isinstance(content, bytes)
            or not 0 < len(content) <= self.max_bytes
            or not isinstance(sha256, str)
            or not _SHA256.fullmatch(sha256)
        ):
            raise ArtifactTransferError("artifact upload content or digest is invalid")
        request = Request(
            self._url(attempt_id, artifact_name),
            data=content,
            method="PUT",
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/octet-stream",
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "Content-Length": str(len(content)),
                "X-OMNIS-Artifact-SHA256": sha256,
            },
        )
        raw, headers = self._request(
            request, expected_status=201, max_response_bytes=_MAX_RECEIPT_BYTES
        )
        if headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise ArtifactTransferError("artifact upload receipt content type is invalid")
        return self._receipt_json(raw)

    def get(self, *, attempt_id: str, artifact_name: str,
            bearer_token: str) -> tuple[ArtifactTransferReceipt, bytes]:
        self._validate_identity(attempt_id, artifact_name)
        token = self._validate_token(bearer_token)
        request = Request(
            self._url(attempt_id, artifact_name),
            method="GET",
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/octet-stream",
                "Accept-Encoding": "identity",
            },
        )
        content, headers = self._request(
            request, expected_status=200, max_response_bytes=self.max_bytes
        )
        if headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/octet-stream":
            raise ArtifactTransferError("artifact download content type is invalid")
        try:
            size_text = headers["X-OMNIS-Artifact-Size"]
            if not re.fullmatch(r"[0-9]{1,12}", size_text):
                raise ValueError("size")
            receipt = ArtifactTransferReceipt(
                attempt_id=headers["X-OMNIS-Attempt-ID"],
                artifact_name=headers["X-OMNIS-Artifact-Name"],
                sha256=headers["X-OMNIS-Artifact-SHA256"],
                size_bytes=int(size_text),
            )
        except (KeyError, TypeError, ValueError):
            raise ArtifactTransferError("artifact download metadata headers are invalid") from None
        if len(content) != receipt.size_bytes:
            raise ArtifactTransferError("artifact download size does not match receipt metadata")
        return receipt, content
