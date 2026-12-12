"""TLS-verifying HTTP transport for the isolated OMNIS queue consumer.

The client sends only the opaque queue envelope to claim ingress and a signed
result envelope to result ingress. Python's default HTTPS certificate and
hostname verification remain enabled; HTTP and URL user-info are forbidden.
"""
from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from typing import Any, Mapping

from .validation_queue_consumer import DefinitiveClaimRejected, WorkerTransportUncertain


class _NoRedirectHandler(HTTPRedirectHandler):
    """Never forward a worker bearer credential to a redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class WorkerHTTPSConfigurationError(ValueError):
    """The worker control-plane HTTPS endpoints are unsafe or incomplete."""


class WorkerHTTPSControlPlaneClient:
    """Bounded HTTPS client for claim and signed-result submission."""

    def __init__(
        self,
        *,
        claim_url: str,
        result_url: str,
        timeout_seconds: int = 15,
        max_response_bytes: int = 524288,
    ) -> None:
        self.claim_url = self._https_url(claim_url, "claim_url")
        self.result_url = self._https_url(result_url, "result_url")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 60:
            raise WorkerHTTPSConfigurationError("timeout_seconds must be between 1 and 60")
        if isinstance(max_response_bytes, bool) or not isinstance(max_response_bytes, int) or not 1024 <= max_response_bytes <= 1048576:
            raise WorkerHTTPSConfigurationError("max_response_bytes must be between 1 KiB and 1 MiB")
        self.timeout_seconds = timeout_seconds
        self.max_response_bytes = max_response_bytes
        self._opener = build_opener(_NoRedirectHandler())

    @staticmethod
    def _https_url(value: str, field: str) -> str:
        if not isinstance(value, str) or len(value) > 2048:
            raise WorkerHTTPSConfigurationError(f"{field} must be an HTTPS URL")
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
        ):
            raise WorkerHTTPSConfigurationError(f"{field} must be HTTPS without user-info or fragments")
        return value

    def _post(self, url: str, payload: Mapping[str, Any], bearer_token: str) -> Any:
        if not isinstance(bearer_token, str) or not bearer_token or len(bearer_token) > 8192:
            raise WorkerTransportUncertain("worker bearer credential is missing or malformed")
        body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(body) > self.max_response_bytes:
            raise WorkerTransportUncertain("worker request exceeds configured transport limit")
        request = Request(
            url,
            data=body,
            method="POST",
            headers={
                "Authorization": "Bearer " + bearer_token,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with self._opener.open(request, timeout=self.timeout_seconds) as response:
                if response.status < 200 or response.status >= 300:
                    raise WorkerTransportUncertain("control plane returned a non-success response")
                raw = response.read(self.max_response_bytes + 1)
                if len(raw) > self.max_response_bytes:
                    raise WorkerTransportUncertain("control-plane response exceeded configured limit")
                try:
                    return json.loads(raw)
                except (ValueError, UnicodeError) as exc:
                    raise WorkerTransportUncertain("control-plane response was not valid JSON") from exc
        except HTTPError as exc:
            if url == self.claim_url and 400 <= exc.code < 500 and exc.code not in {408, 425, 429}:
                raise DefinitiveClaimRejected("claim was definitively rejected") from exc
            raise WorkerTransportUncertain("control-plane HTTP outcome is not confirmed") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise WorkerTransportUncertain("control-plane transport outcome is unknown") from exc

    def claim(self, message: Mapping[str, str], bearer_token: str) -> Mapping[str, Any]:
        """Claim a single-use dispatch through HTTPS; no identity headers are accepted."""
        result = self._post(self.claim_url, message, bearer_token)
        if not isinstance(result, dict):
            raise WorkerTransportUncertain("claim response schema is invalid")
        return result

    def submit_result(self, envelope: Mapping[str, Any], bearer_token: str) -> Any:
        """Submit a signed result; return only after a 2xx collector response."""
        return self._post(self.result_url, envelope, bearer_token)
