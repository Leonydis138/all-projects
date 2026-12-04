"""HTTPS-only scheduler transport for immutable prepared-attempt artifacts.

This client is a transport primitive, not an authorization or publication gate.
The caller must prepare the attempt in the authoritative ledger, issue a
scheduler-scoped credential for the exact attempt/worker, verify both receipts,
and only then publish the queue message.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

_ARTIFACT_NAMES = frozenset({"snapshot.tar", "patch.diff"})
_DEFAULT_MAX_BYTES = 128 * 1024 * 1024


class SchedulerArtifactTransportConfigurationError(ValueError):
    """The scheduler artifact endpoint or transport limits are unsafe."""


class SchedulerArtifactTransportUncertain(RuntimeError):
    """The upload outcome is not confirmed; never reuse the attempt."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SchedulerArtifactUploadClient:
    """Upload only the two supported artifacts and validate server receipts."""

    def __init__(
        self,
        *,
        base_url: str,
        timeout_seconds: int = 20,
        max_artifact_bytes: int = _DEFAULT_MAX_BYTES,
        opener: Any | None = None,
    ) -> None:
        if not isinstance(base_url, str) or len(base_url) > 2048:
            raise SchedulerArtifactTransportConfigurationError("base_url must be an HTTPS origin")
        parsed = urlsplit(base_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise SchedulerArtifactTransportConfigurationError(
                "base_url must use HTTPS and contain no user-info, query, or fragment"
            )
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 60:
            raise SchedulerArtifactTransportConfigurationError("timeout_seconds must be between 1 and 60")
        if (
            isinstance(max_artifact_bytes, bool)
            or not isinstance(max_artifact_bytes, int)
            or not 1 <= max_artifact_bytes <= _DEFAULT_MAX_BYTES
        ):
            raise SchedulerArtifactTransportConfigurationError("max_artifact_bytes is outside policy")
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_artifact_bytes = max_artifact_bytes
        self._opener = opener or build_opener(_NoRedirect())

    @staticmethod
    def _attempt(value: str) -> str:
        from uuid import UUID
        try:
            normalized = str(UUID(value))
        except (TypeError, ValueError, AttributeError) as exc:
            raise SchedulerArtifactTransportUncertain("attempt_id must be a canonical UUID") from exc
        if normalized != value:
            raise SchedulerArtifactTransportUncertain("attempt_id must be a canonical UUID")
        return normalized

    def _read_artifact(self, value: bytes | bytearray | memoryview | str | Path) -> bytes:
        if isinstance(value, (bytes, bytearray, memoryview)):
            content = bytes(value)
        elif isinstance(value, (str, Path)):
            path = Path(value)
            try:
                if path.is_symlink() or not path.is_file():
                    raise SchedulerArtifactTransportUncertain("artifact must be a regular non-symlink file")
                if path.stat().st_size > self.max_artifact_bytes:
                    raise SchedulerArtifactTransportUncertain("artifact exceeds configured size limit")
                content = path.read_bytes()
            except OSError as exc:
                raise SchedulerArtifactTransportUncertain("artifact could not be read") from exc
        else:
            raise SchedulerArtifactTransportUncertain("artifact input type is unsupported")
        if not content or len(content) > self.max_artifact_bytes:
            raise SchedulerArtifactTransportUncertain("artifact is empty or exceeds configured size limit")
        return content

    def upload(
        self,
        *,
        attempt_id: str,
        worker_id: str,
        credential: str,
        snapshot: bytes | bytearray | memoryview | str | Path,
        patch: bytes | bytearray | memoryview | str | Path,
    ) -> dict[str, dict[str, Any]]:
        """Upload snapshot and patch; return only after both exact receipts validate.

        A partial or ambiguous upload is not retried here. The attempt must be
        reconciled by its owner and must never be republished with new content.
        """
        attempt = self._attempt(attempt_id)
        if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 128:
            raise SchedulerArtifactTransportUncertain("worker_id is invalid")
        if (
            not isinstance(credential, str)
            or not credential
            or len(credential) > 8192
            or credential.strip() != credential
            or any(char.isspace() for char in credential)
        ):
            raise SchedulerArtifactTransportUncertain("scheduler upload credential is malformed")

        receipts: dict[str, dict[str, Any]] = {}
        for name, source in (("snapshot.tar", snapshot), ("patch.diff", patch)):
            content = self._read_artifact(source)
            digest = hashlib.sha256(content).hexdigest()
            url = (
                f"{self.base_url}/v1/scheduler/attempts/{quote(attempt, safe='')}"
                f"/artifacts/{quote(name, safe='')}"
            )
            request = Request(
                url,
                data=content,
                method="PUT",
                headers={
                    "Authorization": "Bearer " + credential,
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(len(content)),
                    "Content-Encoding": "identity",
                    "X-Omnis-Artifact-SHA256": digest,
                    "X-Omnis-Worker-ID": worker_id,
                    "Accept": "application/json",
                },
            )
            try:
                with self._opener.open(request, timeout=self.timeout_seconds) as response:
                    if response.status < 200 or response.status >= 300:
                        raise SchedulerArtifactTransportUncertain("artifact service returned a non-success response")
                    raw = response.read(16385)
                    if len(raw) > 16384:
                        raise SchedulerArtifactTransportUncertain("artifact receipt exceeds response limit")
            except HTTPError as exc:
                raise SchedulerArtifactTransportUncertain(
                    "artifact upload outcome is not confirmed; reconcile the attempt"
                ) from exc
            except (URLError, TimeoutError, OSError) as exc:
                raise SchedulerArtifactTransportUncertain(
                    "artifact upload transport outcome is unknown; reconcile the attempt"
                ) from exc
            try:
                receipt = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeError) as exc:
                raise SchedulerArtifactTransportUncertain("artifact receipt is not valid JSON") from exc
            if (
                not isinstance(receipt, dict)
                or set(receipt) != {"attempt_id", "artifact_name", "sha256", "size_bytes"}
                or receipt.get("attempt_id") != attempt
                or receipt.get("artifact_name") != name
                or receipt.get("sha256") != digest
                or receipt.get("size_bytes") != len(content)
                or isinstance(receipt.get("size_bytes"), bool)
            ):
                raise SchedulerArtifactTransportUncertain("artifact receipt does not match uploaded content")
            receipts[name] = receipt
        if set(receipts) != _ARTIFACT_NAMES:
            raise SchedulerArtifactTransportUncertain("both immutable artifact receipts are required")
        return receipts
