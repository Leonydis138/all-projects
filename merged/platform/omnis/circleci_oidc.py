"""Fail-closed CircleCI OIDC verification and attempt-scoped credential exchange.

JWKS retrieval/caching is an infrastructure concern and is injected. This code
never trusts CircleCI environment variables as identity proof and never logs
or persists the incoming OIDC bearer token.
"""
from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives import hashes


class CircleCIOIDCError(ValueError):
    """CircleCI workload identity could not be verified or exchanged."""


def _b64url(value: str) -> bytes:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise CircleCIOIDCError("OIDC token encoding is malformed")
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, TypeError) as exc:
        raise CircleCIOIDCError("OIDC token encoding is malformed") from exc
    if base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != value:
        raise CircleCIOIDCError("OIDC token encoding is not canonical")
    return raw


def _json_object(raw: bytes) -> dict[str, Any]:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    except (UnicodeError, ValueError, TypeError) as exc:
        raise CircleCIOIDCError("OIDC JWT JSON is malformed") from exc
    if not isinstance(value, dict):
        raise CircleCIOIDCError("OIDC JWT segment must be an object")
    return value


def _canonical_uuid(value: str, field: str) -> str:
    try:
        normalized = str(UUID(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise CircleCIOIDCError(f"{field} must be a canonical UUID") from exc
    if normalized != value:
        raise CircleCIOIDCError(f"{field} must be a canonical UUID")
    return normalized


@dataclass(frozen=True, slots=True)
class CircleCIIdentity:
    issuer: str
    subject: str
    project_id: str
    workflow_id: str
    job_id: str
    vcs_origin: str
    vcs_ref: str
    issued_at: int
    expires_at: int
    token_version: str = "v2"
    config_source: str | None = None
    config_ref: str | None = None


class CircleCIOIDCVerifier:
    """Verify RS256 CircleCI V2/V3 JWTs against a caller-supplied trusted JWKS set.

V3 mode binds both the checked-out repository/ref and the repository/ref that
supplied the pipeline configuration. Production callers should pin all four.
"""

    def __init__(self, *, organization_id: str, project_id: str,
                 allowed_vcs_origin: str, allowed_vcs_ref_prefix: str,
                 jwks_provider: Callable[[], Mapping[str, Any]],
                 clock: Callable[[], float] = time.time, clock_skew_seconds: int = 30,
                 audience: str | None = None, token_version: str = "v2",
                 allowed_config_source: str | None = None,
                 allowed_config_ref: str | None = None,
                 allowed_checkout_ref: str | None = None):
        self.organization_id = _canonical_uuid(organization_id, "organization_id")
        self.project_id = _canonical_uuid(project_id, "project_id")
        if not isinstance(allowed_vcs_origin, str) or not allowed_vcs_origin.startswith("https://"):
            raise ValueError("allowed_vcs_origin must be an HTTPS origin")
        if not isinstance(allowed_vcs_ref_prefix, str) or not allowed_vcs_ref_prefix.startswith("refs/"):
            raise ValueError("allowed_vcs_ref_prefix must be a refs/ prefix")
        if not isinstance(token_version, str) or token_version not in {"v2", "v3"}:
            raise ValueError("token_version must be v2 or v3")
        if token_version == "v3":
            if not isinstance(allowed_checkout_ref, str) or not allowed_checkout_ref.startswith("refs/"):
                raise ValueError("V3 tokens require an exact checkout ref")
            if not isinstance(allowed_config_source, str) or not allowed_config_source or "://" in allowed_config_source:
                raise ValueError("V3 tokens require an exact config source without a URL scheme")
            if not isinstance(allowed_config_ref, str) or not allowed_config_ref.startswith("refs/"):
                raise ValueError("V3 tokens require an exact config ref")
        if not callable(jwks_provider) or not callable(clock):
            raise ValueError("JWKS provider and clock must be callable")
        if isinstance(clock_skew_seconds, bool) or not isinstance(clock_skew_seconds, int) or not 0 <= clock_skew_seconds <= 120:
            raise ValueError("clock skew must be between 0 and 120 seconds")
        self.issuer = f"https://oidc.circleci.com/org/{self.organization_id}"
        self.audience = _canonical_uuid(
            audience if audience is not None else (
                self.organization_id if token_version == "v3" else self.project_id
            ),
            "audience",
        )
        self.allowed_vcs_origin = allowed_vcs_origin.rstrip("/")
        self.allowed_vcs_ref_prefix = allowed_vcs_ref_prefix
        self.token_version = token_version
        self.allowed_checkout_source = self.allowed_vcs_origin.removeprefix("https://")
        self.allowed_config_source = allowed_config_source
        self.allowed_config_ref = allowed_config_ref
        self.allowed_checkout_ref = allowed_checkout_ref
        self.jwks_provider = jwks_provider
        self.clock = clock
        self.clock_skew_seconds = clock_skew_seconds

    def verify(self, token: str) -> CircleCIIdentity:
        if not isinstance(token, str) or not 1 <= len(token) <= 16384:
            raise CircleCIOIDCError("OIDC token is missing or exceeds the size limit")
        parts = token.split(".")
        if len(parts) != 3:
            raise CircleCIOIDCError("OIDC token must be a compact JWT")
        header = _json_object(_b64url(parts[0]))
        claims = _json_object(_b64url(parts[1]))
        signature = _b64url(parts[2])
        if set(header) - {"alg", "kid", "typ"} or header.get("alg") != "RS256":
            raise CircleCIOIDCError("OIDC JWT algorithm or header is not accepted")
        kid = header.get("kid")
        if not isinstance(kid, str) or not 1 <= len(kid) <= 256:
            raise CircleCIOIDCError("OIDC JWT key identifier is missing")
        jwks = self.jwks_provider()
        keys = jwks.get("keys") if isinstance(jwks, Mapping) else None
        matches = [key for key in keys or [] if isinstance(key, Mapping) and key.get("kid") == kid]
        if len(matches) != 1:
            raise CircleCIOIDCError("OIDC signing key is not present uniquely in trusted JWKS")
        jwk = matches[0]
        if jwk.get("kty") != "RSA" or jwk.get("use", "sig") != "sig" or jwk.get("alg", "RS256") != "RS256":
            raise CircleCIOIDCError("OIDC signing key type or usage is not accepted")
        try:
            modulus = int.from_bytes(_b64url(jwk["n"]), "big")
            exponent = int.from_bytes(_b64url(jwk["e"]), "big")
            if modulus.bit_length() < 2048:
                raise CircleCIOIDCError(
                    "OIDC RSA signing key must be at least 2048 bits"
                )
            public_key = rsa.RSAPublicNumbers(exponent, modulus).public_key()
            public_key.verify(signature, (parts[0] + "." + parts[1]).encode("ascii"),
                              padding.PKCS1v15(), hashes.SHA256())
        except CircleCIOIDCError:
            raise
        except Exception as exc:
            raise CircleCIOIDCError("OIDC JWT signature verification failed") from exc

        now = int(self.clock())
        try:
            issued = claims["iat"]
            expires = claims["exp"]
            not_before = claims.get("nbf", issued)
        except KeyError as exc:
            raise CircleCIOIDCError("OIDC JWT time claims are incomplete") from exc
        for name, value in (("iat", issued), ("exp", expires), ("nbf", not_before)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise CircleCIOIDCError(f"OIDC {name} claim must be an integer timestamp")
        skew = self.clock_skew_seconds
        if issued > now + skew or not_before > now + skew or expires <= now - skew or expires <= issued:
            raise CircleCIOIDCError("OIDC JWT is expired or not yet valid")
        if expires - issued > 3600:
            raise CircleCIOIDCError("OIDC JWT lifetime exceeds CircleCI token policy")
        if claims.get("iss") != self.issuer:
            raise CircleCIOIDCError("OIDC issuer does not match the configured CircleCI organization")
        audience = claims.get("aud")
        if audience != self.audience and not (
            isinstance(audience, list) and self.audience in audience and len(audience) == 1
        ):
            raise CircleCIOIDCError("OIDC audience does not match the configured CircleCI audience")
        project_id = claims.get("oidc.circleci.com/project-id")
        workflow_id = claims.get("oidc.circleci.com/workflow-id")
        job_id = claims.get("oidc.circleci.com/job-id")
        subject = claims.get("sub")
        if self.token_version == "v3":
            vcs_origin = claims.get("oidc.circleci.com/checkout-source")
            vcs_ref = claims.get("oidc.circleci.com/checkout-ref")
            config_source = claims.get("oidc.circleci.com/config-source")
            config_ref = claims.get("oidc.circleci.com/config-ref")
        else:
            vcs_origin = claims.get("oidc.circleci.com/vcs-origin")
            vcs_ref = claims.get("oidc.circleci.com/vcs-ref")
            config_source = claims.get("oidc.circleci.com/config-source")
            config_ref = claims.get("oidc.circleci.com/config-ref")
        for field, value in (("project-id", project_id), ("workflow-id", workflow_id), ("job-id", job_id)):
            _canonical_uuid(value, f"CircleCI {field}")
        if project_id != self.project_id:
            raise CircleCIOIDCError("OIDC project claim does not match configured project")
        if not isinstance(subject, str) or not subject or len(subject) > 1024:
            raise CircleCIOIDCError("OIDC subject is missing or malformed")
        if self.token_version == "v3":
            if vcs_origin != self.allowed_checkout_source:
                raise CircleCIOIDCError("OIDC checkout source is not allowed")
            if vcs_ref != self.allowed_checkout_ref:
                raise CircleCIOIDCError("OIDC checkout ref does not match the configured exact ref")
            if config_source != self.allowed_config_source:
                raise CircleCIOIDCError("OIDC config source is not allowed")
            if config_ref != self.allowed_config_ref:
                raise CircleCIOIDCError("OIDC config ref does not match the configured exact ref")
            identity_vcs_origin = "https://" + vcs_origin
        else:
            if vcs_origin != self.allowed_vcs_origin:
                raise CircleCIOIDCError("OIDC VCS origin is not allowed")
            if not isinstance(vcs_ref, str) or not vcs_ref.startswith(self.allowed_vcs_ref_prefix):
                raise CircleCIOIDCError("OIDC VCS ref is outside the allowed branch prefix")
            identity_vcs_origin = vcs_origin
        return CircleCIIdentity(
            self.issuer, subject, project_id, workflow_id, job_id,
            identity_vcs_origin, vcs_ref, issued, expires,
            self.token_version, config_source, config_ref,
        )


class CircleCIAttemptCredentialExchange:
    """Exchanges a verified CircleCI identity for an attempt-bound worker token.

    ``authorize_attempt`` must query authoritative dispatch state and ensure
    project/workflow/job are authorized for the still-active attempt. The
    issuer callback must issue a short-lived credential (maximum 300 seconds).
    """

    def __init__(self, *, verifier: CircleCIOIDCVerifier,
                 authorize_attempt: Callable[[CircleCIIdentity, str], str | None],
                 issue_credential: Callable[[str, str], str]):
        if not callable(authorize_attempt) or not callable(issue_credential):
            raise ValueError("attempt authorization and credential issuer callbacks are required")
        self.verifier = verifier
        self.authorize_attempt = authorize_attempt
        self.issue_credential = issue_credential

    def exchange(self, *, oidc_token: str, attempt_id: str) -> str:
        attempt = _canonical_uuid(attempt_id, "attempt_id")
        identity = self.verifier.verify(oidc_token)
        worker_id = self.authorize_attempt(identity, attempt)
        if not isinstance(worker_id, str) or not worker_id:
            raise CircleCIOIDCError("CircleCI identity is not authorized for this active attempt")
        credential = self.issue_credential(worker_id, attempt)
        if not isinstance(credential, str) or not credential or len(credential) > 8192:
            raise CircleCIOIDCError("credential issuer returned an invalid worker credential")
        return credential
