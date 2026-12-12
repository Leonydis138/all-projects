"""Fail-closed production wiring for CircleCI OIDC attempt credential exchange."""
from __future__ import annotations

import base64
import binascii
import hmac
import json
import os
import re
import threading
import time
from typing import Mapping
from urllib.parse import urlsplit
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

from .circleci_attempt_authorizer import PostgresCircleCIAttemptAuthorizer
from .circleci_credential_exchange import create_circleci_credential_exchange_router
from .circleci_lineage import CircleCIAPIv2Reader
from .circleci_oidc import CircleCIOIDCVerifier
from .validation_protocol import key_id_for_public_key, public_key_bytes
from .validation_worker_credentials import issue_worker_credential

_ENABLED = "OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_ENABLED"
_TLS_ACK = "OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_HTTPS_TERMINATION_CONFIRMED"
_TRANSPORT_SECRET = "OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_TRANSPORT_SECRET"
_DSN = "OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_DATABASE_URL"
_ORGANIZATION = "OMNIS_CIRCLECI_ORGANIZATION_ID"
_PROJECT = "OMNIS_CIRCLECI_PROJECT_ID"
_PIPELINE_DEFINITION_ID = "OMNIS_CIRCLECI_PIPELINE_DEFINITION_ID"
_PROJECT_SLUG = "OMNIS_CIRCLECI_PROJECT_SLUG"
_CHECKOUT_SOURCE = "OMNIS_CIRCLECI_CHECKOUT_SOURCE"
_CHECKOUT_REF = "OMNIS_CIRCLECI_CHECKOUT_REF"
_CONFIG_SOURCE = "OMNIS_CIRCLECI_CONFIG_SOURCE"
_CONFIG_REF = "OMNIS_CIRCLECI_CONFIG_REF"
_WORKER_ID = "OMNIS_CIRCLECI_WORKER_ID"
_JOB_NAME = "OMNIS_CIRCLECI_WORKER_JOB_NAME"
_API_TOKEN = "OMNIS_CIRCLECI_READ_API_TOKEN"
_PRIVATE_KEY = "OMNIS_CIRCLECI_WORKER_CREDENTIAL_PRIVATE_KEY_B64"
_PUBLIC_KEYS = "OMNIS_CIRCLECI_WORKER_PUBLIC_KEYS_JSON"
_WORKER_IDS = "OMNIS_CIRCLECI_WORKER_IDS_JSON"
_REQUIRED = (
    _TLS_ACK, _TRANSPORT_SECRET, _DSN,
    _ORGANIZATION, _PROJECT, _PIPELINE_DEFINITION_ID, _PROJECT_SLUG, _CHECKOUT_SOURCE,
    _CHECKOUT_REF, _CONFIG_SOURCE, _CONFIG_REF, _WORKER_ID,
    _JOB_NAME, _API_TOKEN, _PRIVATE_KEY, _PUBLIC_KEYS, _WORKER_IDS,
)
_IDENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_SOURCE = re.compile(r"(?:github\.com|bitbucket\.org)/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_PROJECT_SLUG_PATTERN = re.compile(r"^(gh|github|bitbucket|bb|circleci)/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class CircleCIScopeResolutionError(RuntimeError):
    """No active tenant principal is authorized for the verified CircleCI attempt."""


class CircleCIScopeDatabaseUnavailable(RuntimeError):
    """The trusted scope resolver database could not provide a safe answer."""


class PostgresCircleCIScopeResolver:
    """Resolve tenant scope from the persisted attempt using a narrow SQL function."""

    def __init__(self, *, connect_factory):
        if not callable(connect_factory):
            raise ValueError("connect_factory must be callable")
        self.connect_factory = connect_factory

    def resolve(
        self,
        *,
        attempt_id: str,
        project_id: str,
        project_slug: str,
        pipeline_definition_id: str,
        worker_id: str,
    ) -> Mapping[str, str]:
        attempt = _uuid(attempt_id, "attempt_id")
        project = _uuid(project_id, "project_id")
        definition = _uuid(pipeline_definition_id, "pipeline_definition_id")
        if not _PROJECT_SLUG_PATTERN.fullmatch(project_slug):
            raise CircleCIScopeResolutionError("project scope is invalid")
        if not _IDENTITY.fullmatch(worker_id):
            raise CircleCIScopeResolutionError("worker scope is invalid")
        try:
            with self.connect_factory() as db:
                with db.cursor() as cur:
                    cur.execute(
                        """SELECT tenant_id, principal_id
                             FROM omnis.resolve_circleci_exchange_scope(%s, %s, %s, %s, %s)""",
                        (attempt, project, project_slug, definition, worker_id),
                    )
                    row = cur.fetchone()
        except Exception:
            raise CircleCIScopeDatabaseUnavailable(
                "CircleCI attempt scope resolution is unavailable"
            ) from None
        if (
            not isinstance(row, Mapping)
            or set(row) != {"tenant_id", "principal_id"}
            or row.get("tenant_id") is None
            or row.get("principal_id") is None
        ):
            raise CircleCIScopeResolutionError("CircleCI attempt scope is not authorized")
        try:
            tenant_id = str(UUID(str(row["tenant_id"])))
            principal_id = str(UUID(str(row["principal_id"])))
        except (TypeError, ValueError, AttributeError):
            raise CircleCIScopeDatabaseUnavailable(
                "CircleCI attempt scope is malformed"
            ) from None
        return {"tenant_id": tenant_id, "principal_id": principal_id}


class PostgresCircleCIExchangeLedger:
    """Read-only authorizer adapter backed only by a narrow SECURITY DEFINER function."""

    def __init__(
        self,
        *,
        connect_factory,
        project_id: str,
        project_slug: str,
        pipeline_definition_id: str,
        worker_id: str,
    ):
        if not callable(connect_factory):
            raise ValueError("connect_factory must be callable")
        self.connect_factory = connect_factory
        self.project_id = _uuid(project_id, "project_id")
        self.project_slug = project_slug
        self.pipeline_definition_id = _uuid(
            pipeline_definition_id, "pipeline_definition_id"
        )
        self.worker_id = worker_id

    def get(self, *, tenant_id: str, principal_id: str, attempt_id: str):
        tenant = _uuid(tenant_id, "tenant_id")
        principal = _uuid(principal_id, "principal_id")
        attempt = _uuid(attempt_id, "attempt_id")
        try:
            with self.connect_factory() as db:
                with db.cursor() as cur:
                    cur.execute(
                        """SELECT tenant_id, principal_id, attempt_id,
                                  circleci_project_id, circleci_project_slug,
                                  state, circleci_pipeline_id, worker_id,
                                  parent_attempt_state
                             FROM omnis.get_circleci_attempt_authorization_record(
                                  %s, %s, %s, %s, %s, %s, %s
                             )""",
                        (
                            tenant,
                            principal,
                            attempt,
                            self.project_id,
                            self.project_slug,
                            self.pipeline_definition_id,
                            self.worker_id,
                        ),
                    )
                    row = cur.fetchone()
        except Exception:
            raise RuntimeError("CircleCI dispatch authorization lookup unavailable") from None
        if row is None:
            return None
        if not isinstance(row, Mapping):
            raise RuntimeError("CircleCI dispatch authorization lookup returned an invalid record")
        result = dict(row)
        for key in (
            "tenant_id", "principal_id", "attempt_id",
            "circleci_project_id", "circleci_pipeline_id",
        ):
            if result.get(key) is not None:
                try:
                    result[key] = str(UUID(str(result[key])))
                except (TypeError, ValueError, AttributeError):
                    raise RuntimeError(
                        "CircleCI dispatch authorization lookup returned malformed identifiers"
                    ) from None
        return result


class CircleCICredentialExchangeRuntimeConfigurationError(ValueError):
    """The CircleCI OIDC exchange route has unsafe or incomplete settings."""


def _uuid(raw: str, name: str) -> str:
    try:
        normalized = str(UUID(raw))
    except (TypeError, ValueError, AttributeError) as exc:
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            f"{name} must be a canonical UUID"
        ) from exc
    if normalized != raw:
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            f"{name} must be a canonical UUID"
        )
    return normalized


def _private_key(raw: str) -> Ed25519PrivateKey:
    if not isinstance(raw, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", raw):
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            f"{_PRIVATE_KEY} must be an unpadded base64url Ed25519 seed"
        )
    try:
        padded = raw + "=" * (-len(raw) % 4)
        seed = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            "CircleCI worker signing key encoding is invalid"
        ) from exc
    if len(seed) != 32 or base64.urlsafe_b64encode(seed).decode("ascii").rstrip("=") != raw:
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            "CircleCI worker signing key must decode to exactly 32 canonical bytes"
        )
    return Ed25519PrivateKey.from_private_bytes(seed)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


class CircleCIJWKSProvider:
    """Bounded HTTPS-only CircleCI JWKS reader with a short in-memory cache."""

    def __init__(self, organization_id: str, *, cache_seconds: int = 300):
        self.url = f"https://oidc.circleci.com/org/{organization_id}/.well-known/jwks.json"
        self.cache_seconds = cache_seconds
        self._lock = threading.Lock()
        self._expires_at = 0.0
        self._cached: dict[str, object] | None = None

    def __call__(self) -> Mapping[str, object]:
        with self._lock:
            now = time.monotonic()
            if self._cached is not None and now < self._expires_at:
                return self._cached
            try:
                import httpx
                with httpx.Client(timeout=5.0, follow_redirects=False, verify=True) as client:
                    response = client.get(self.url, headers={"Accept": "application/json"})
                if response.status_code != 200 or len(response.content) > 65_536:
                    raise ValueError("jwks_response_rejected")
                value = json.loads(
                    response.content.decode("utf-8"),
                    object_pairs_hook=_unique_object,
                )
                if (
                    not isinstance(value, dict)
                    or not isinstance(value.get("keys"), list)
                    or not value["keys"]
                    or any(not isinstance(key, dict) for key in value["keys"])
                ):
                    raise ValueError("jwks_schema_invalid")
            except Exception as exc:
                raise RuntimeError("trusted CircleCI JWKS is unavailable") from exc
            self._cached = value
            self._expires_at = now + self.cache_seconds
            return value


def build_circleci_credential_exchange_router_from_env(
    environ: Mapping[str, str] | None = None,
):
    """Mount attempt-bound OIDC exchange only with pinned provenance and trust."""
    env = os.environ if environ is None else environ
    enabled = env.get(_ENABLED, "").strip().lower()
    present = [name for name in _REQUIRED if env.get(name, "").strip()]
    if enabled not in {"", "true", "false"}:
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            f"{_ENABLED} must be true or false"
        )
    if enabled != "true":
        if present:
            state = "explicitly disabled" if enabled == "false" else "missing its enable flag"
            raise CircleCICredentialExchangeRuntimeConfigurationError(
                f"CircleCI credential exchange settings are present while the route is {state}"
            )
        return None

    missing = [name for name in _REQUIRED if not env.get(name, "").strip()]
    if missing:
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            "CircleCI credential exchange is enabled but settings are missing: "
            + ", ".join(missing)
        )
    if env[_TLS_ACK].strip().lower() != "true":
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            f"{_TLS_ACK} must be true before mounting the bearer-token endpoint"
        )

    transport_secret = env[_TRANSPORT_SECRET].strip()
    if len(transport_secret) < 32 or len(transport_secret) > 512:
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            f"{_TRANSPORT_SECRET} must contain 32-512 characters"
        )
    dsn = env[_DSN].strip()
    try:
        parsed = urlsplit(dsn)
    except ValueError as exc:
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            f"{_DSN} must be a valid PostgreSQL URL"
        ) from exc
    if (
        parsed.scheme not in {"postgresql", "postgres"}
        or parsed.username != "omnis_validation_circleci_exchange_login"
        or not parsed.hostname
        or not parsed.path.strip("/")
    ):
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            f"{_DSN} must use the function-only omnis_validation_circleci_exchange_login role"
        )

    organization = _uuid(env[_ORGANIZATION].strip(), _ORGANIZATION)
    project = _uuid(env[_PROJECT].strip(), _PROJECT)
    pipeline_definition = _uuid(env[_PIPELINE_DEFINITION_ID].strip(), _PIPELINE_DEFINITION_ID)
    project_slug = env[_PROJECT_SLUG].strip()
    checkout_source = env[_CHECKOUT_SOURCE].strip()
    config_source = env[_CONFIG_SOURCE].strip()
    checkout_ref = env[_CHECKOUT_REF].strip()
    config_ref = env[_CONFIG_REF].strip()
    worker_id = env[_WORKER_ID].strip()
    job_name = env[_JOB_NAME].strip()
    if not _PROJECT_SLUG_PATTERN.fullmatch(project_slug):
        raise CircleCICredentialExchangeRuntimeConfigurationError("CircleCI project slug is invalid")
    if not _SOURCE.fullmatch(checkout_source) or not _SOURCE.fullmatch(config_source):
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            "CircleCI checkout/config source must be provider/owner/repository"
        )
    if not _IDENTITY.fullmatch(worker_id):
        raise CircleCICredentialExchangeRuntimeConfigurationError("CircleCI worker identity is invalid")
    if not job_name or len(job_name) > 128 or any(ord(c) < 32 or ord(c) == 127 for c in job_name):
        raise CircleCICredentialExchangeRuntimeConfigurationError("CircleCI worker job name is invalid")
    if job_name != "omnis-validation-attempt":
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            f"{_JOB_NAME} must equal omnis-validation-attempt"
        )
    api_token = env[_API_TOKEN].strip()
    if not 1 <= len(api_token) <= 4096:
        raise CircleCICredentialExchangeRuntimeConfigurationError("CircleCI read API token is invalid")

    signing_key = _private_key(env[_PRIVATE_KEY].strip())
    try:
        public_keys = json.loads(env[_PUBLIC_KEYS], object_pairs_hook=_unique_object)
        worker_ids = json.loads(env[_WORKER_IDS], object_pairs_hook=_unique_object)
    except (TypeError, ValueError) as exc:
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            "CircleCI worker key mappings must be valid JSON without duplicate keys"
        ) from exc
    if not isinstance(public_keys, dict) or not isinstance(worker_ids, dict):
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            "CircleCI worker key mappings must be JSON objects"
        )
    public_key = public_key_bytes(signing_key)
    key_id = key_id_for_public_key(public_key)
    encoded_public_key = base64.urlsafe_b64encode(public_key).decode("ascii").rstrip("=")
    if public_keys.get(key_id) != encoded_public_key or worker_ids.get(key_id) != worker_id:
        raise CircleCICredentialExchangeRuntimeConfigurationError(
            "CircleCI credential signing key must match the claim-route public key and worker identity mappings"
        )
    verifier = CircleCIOIDCVerifier(
        organization_id=organization,
        project_id=project,
        allowed_vcs_origin="https://" + checkout_source,
        allowed_vcs_ref_prefix="refs/heads/",
        jwks_provider=CircleCIJWKSProvider(organization),
        token_version="v3",
        allowed_checkout_ref=checkout_ref,
        allowed_config_source=config_source,
        allowed_config_ref=config_ref,
    )
    api_reader = CircleCIAPIv2Reader(api_token=api_token)
    from psycopg.rows import dict_row
    from .postgres_connection import connect_postgres

    def connect():
        return connect_postgres(dsn, dict_row, statement_timeout_ms=5_000)

    scope_resolver = PostgresCircleCIScopeResolver(connect_factory=connect)
    ledger = PostgresCircleCIExchangeLedger(
        connect_factory=connect,
        project_id=project,
        project_slug=project_slug,
        pipeline_definition_id=pipeline_definition,
        worker_id=worker_id,
    )

    async def resolve_scope(request: Request) -> Mapping[str, str]:
        supplied = request.headers.get("x-omnis-circleci-exchange-key", "")
        if not hmac.compare_digest(supplied, transport_secret):
            raise HTTPException(status_code=401, detail="exchange_transport_not_authorized")
        attempt_id = getattr(request.state, "circleci_attempt_id", None)
        identity = getattr(request.state, "circleci_identity", None)
        if not isinstance(attempt_id, str) or identity is None:
            raise HTTPException(status_code=401, detail="circleci_attempt_scope_not_authorized")
        try:
            return await run_in_threadpool(
                scope_resolver.resolve,
                attempt_id=attempt_id,
                project_id=getattr(identity, "project_id", None),
                project_slug=project_slug,
                pipeline_definition_id=pipeline_definition,
                worker_id=worker_id,
            )
        except CircleCIScopeDatabaseUnavailable:
            raise HTTPException(
                status_code=503, detail="circleci_scope_resolution_unavailable"
            ) from None
        except CircleCIScopeResolutionError:
            raise HTTPException(
                status_code=401, detail="circleci_attempt_scope_not_authorized"
            ) from None

    def authorizer_factory(tenant_id: str, principal_id: str):
        return PostgresCircleCIAttemptAuthorizer(
            ledger=ledger,
            get_json=api_reader,
            tenant_id=tenant_id,
            principal_id=principal_id,
            worker_id=worker_id,
            expected_job_name=job_name,
            expected_project_slug=project_slug,
        )

    return create_circleci_credential_exchange_router(
        verifier=verifier,
        resolve_scope=resolve_scope,
        authorizer_factory=authorizer_factory,
        worker_signing_private_key=signing_key,
        lifetime_seconds=120,
        require_https=True,
    )
