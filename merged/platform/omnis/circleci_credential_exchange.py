"""HTTPS-only CircleCI OIDC exchange endpoint for attempt-bound worker credentials.

The host must inject an authenticated server-side tenant/principal resolver,
trusted OIDC verifier, tenant-scoped authorizer factory, and an out-of-band
Ed25519 worker signing key. No tenant, principal, worker, or pipeline identity
is accepted from the HTTP body or headers.
"""
from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Mapping
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from .circleci_attempt_authorizer import (
    CircleCIAttemptAuthorizationError,
    CircleCIAttemptAuthorizationUnavailable,
)
from .circleci_oidc import CircleCIOIDCError
from .validation_worker_credentials import (
    WORKER_CREDENTIAL_AUDIENCE,
    WorkerCredentialError,
    issue_worker_credential,
)

_MAX_BODY_BYTES = 2048
_MAX_OIDC_TOKEN_BYTES = 16384
_SCOPE_KEYS = {"tenant_id", "principal_id"}


class CircleCICredentialRouteConfigurationError(ValueError):
    """Unsafe or incomplete credential-exchange route configuration."""


def _canonical_uuid(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise CircleCICredentialRouteConfigurationError(f"{field} must be a canonical UUID")
    try:
        normalized = str(UUID(value))
    except (TypeError, ValueError, AttributeError):
        raise CircleCICredentialRouteConfigurationError(f"{field} must be a canonical UUID") from None
    if normalized != value:
        raise CircleCICredentialRouteConfigurationError(f"{field} must be a canonical UUID")
    return normalized


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def create_circleci_credential_exchange_router(
    *,
    verifier: Any,
    resolve_scope: Callable[[Request], Awaitable[Mapping[str, str]]],
    authorizer_factory: Callable[[str, str], Callable[[Any, str], str | None]],
    worker_signing_private_key: Any,
    lifetime_seconds: int = 120,
    require_https: bool = True,
) -> APIRouter:
    """Build the internal OIDC exchange route; all trust dependencies are injected.

    resolve_scope must authenticate the incoming transport identity (for example,
    a verified mTLS client identity) and return only tenant_id/principal_id.
    It must not trust request JSON, arbitrary forwarding headers, or OIDC claims
    to choose the tenant or principal.
    """
    if not callable(getattr(verifier, "verify", None)):
        raise CircleCICredentialRouteConfigurationError("a configured CircleCI OIDC verifier is required")
    if getattr(verifier, "token_version", None) != "v3":
        raise CircleCICredentialRouteConfigurationError("CircleCI credential exchange requires OIDC V3")
    for claim in ("allowed_checkout_ref", "allowed_config_source", "allowed_config_ref"):
        if not isinstance(getattr(verifier, claim, None), str) or not getattr(verifier, claim):
            raise CircleCICredentialRouteConfigurationError(
                "CircleCI OIDC V3 verifier must pin checkout and config provenance"
            )
    if not callable(resolve_scope) or not callable(authorizer_factory):
        raise CircleCICredentialRouteConfigurationError("trusted scope resolver and authorizer factory are required")
    if worker_signing_private_key is None:
        raise CircleCICredentialRouteConfigurationError("an out-of-band worker signing key is required")
    if isinstance(lifetime_seconds, bool) or not isinstance(lifetime_seconds, int) or not 1 <= lifetime_seconds <= 300:
        raise CircleCICredentialRouteConfigurationError("credential lifetime must be between 1 and 300 seconds")
    if not isinstance(require_https, bool) or not require_https:
        raise CircleCICredentialRouteConfigurationError("CircleCI credential exchange requires HTTPS")
    router = APIRouter()

    @router.post("/internal/validation/circleci/credential")
    async def exchange_circleci_credential(request: Request):
        if request.url.scheme.lower() != "https":
            raise HTTPException(status_code=400, detail="https_required")
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPException(status_code=415, detail="application_json_required")
        length = request.headers.get("content-length")
        if length is not None:
            try:
                if int(length) > _MAX_BODY_BYTES:
                    raise HTTPException(status_code=413, detail="request_too_large")
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="content_length_invalid") from exc
        try:
            raw = bytearray()
            async for chunk in request.stream():
                raw.extend(chunk)
                if len(raw) > _MAX_BODY_BYTES:
                    raise HTTPException(status_code=413, detail="request_too_large")
            body = json.loads(raw, object_pairs_hook=_unique_json_object)
            if not isinstance(body, dict) or set(body) != {"attempt_id"}:
                raise ValueError("unsupported_request_shape")
            attempt_id = body["attempt_id"]
            if not isinstance(attempt_id, str) or str(UUID(attempt_id)) != attempt_id:
                raise ValueError("invalid_attempt_id")
        except HTTPException:
            raise
        except (ValueError, TypeError, UnicodeError):
            raise HTTPException(status_code=400, detail="request_invalid") from None

        authorization = request.headers.get("authorization", "")
        scheme, separator, oidc_token = authorization.partition(" ")
        if (
            scheme.lower() != "bearer"
            or not separator
            or not oidc_token
            or oidc_token != oidc_token.strip()
            or " " in oidc_token
        ):
            raise HTTPException(status_code=401, detail="circleci_oidc_token_required")
        if len(oidc_token) > _MAX_OIDC_TOKEN_BYTES:
            raise HTTPException(status_code=401, detail="circleci_oidc_token_invalid")

        # Verify the provider-signed identity before resolving any tenant context.
        try:
            identity = await run_in_threadpool(verifier.verify, oidc_token)
        except CircleCIOIDCError:
            raise HTTPException(status_code=401, detail="circleci_identity_not_authorized") from None

        request.state.circleci_attempt_id = attempt_id
        request.state.circleci_identity = identity

        try:
            scope = await resolve_scope(request)
            if not isinstance(scope, Mapping) or set(scope) != _SCOPE_KEYS:
                raise ValueError("invalid_authenticated_scope")
            tenant_id = _canonical_uuid(scope.get("tenant_id"), "tenant_id")
            principal_id = _canonical_uuid(scope.get("principal_id"), "principal_id")
            authorizer = authorizer_factory(tenant_id, principal_id)
            if not callable(authorizer):
                raise ValueError("invalid_attempt_authorizer")
            worker_id = await run_in_threadpool(authorizer, identity, attempt_id)
            if not isinstance(worker_id, str) or not worker_id:
                raise CircleCIAttemptAuthorizationError("attempt is not authorized")

            credential = await run_in_threadpool(
                issue_worker_credential,
                worker_id=worker_id,
                attempt_id=attempt_id,
                private_key=worker_signing_private_key,
                lifetime_seconds=lifetime_seconds,
                audience=WORKER_CREDENTIAL_AUDIENCE,
            )
            return {"credential": credential, "token_type": "Bearer", "expires_in": lifetime_seconds}
        except CircleCIAttemptAuthorizationUnavailable:
            raise HTTPException(
                status_code=503, detail="circleci_attempt_authorization_unavailable"
            ) from None
        except CircleCIAttemptAuthorizationError:
            raise HTTPException(status_code=401, detail="circleci_identity_not_authorized") from None
        except WorkerCredentialError:
            raise HTTPException(status_code=503, detail="credential_exchange_unavailable") from None
        except HTTPException:
            raise
        except Exception:
            # Do not leak tenant state, provider response details, or credential material.
            raise HTTPException(status_code=503, detail="credential_exchange_unavailable") from None

    return router
