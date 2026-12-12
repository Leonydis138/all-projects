"""Fail-closed opt-in wiring for the remote validation artifact service.

The artifact service uses a dedicated PostgreSQL role and an independent
worker credential keyring. It never falls back to the general API DSN.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Mapping
from urllib.parse import parse_qs, urlsplit

from .validation_artifact_authorizer import PostgresValidationArtifactAuthorizer
from .validation_artifact_service import (
    ImmutableAttemptArtifactStore,
    create_artifact_transfer_router,
)
from .validation_worker_credentials import (
    WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    WorkerCredentialVerifier,
)

_ENABLED = "OMNIS_VALIDATION_ARTIFACT_TRANSFER_ENABLED"
_TLS_ACK = "OMNIS_VALIDATION_ARTIFACT_HTTPS_TERMINATION_CONFIRMED"
_DSN = "OMNIS_VALIDATION_ARTIFACT_DATABASE_URL"
_STORE_ROOT = "OMNIS_VALIDATION_ARTIFACT_STORE_ROOT"
_PUBLIC_KEYS = "OMNIS_VALIDATION_ARTIFACT_WORKER_PUBLIC_KEYS_JSON"
_WORKER_IDS = "OMNIS_VALIDATION_ARTIFACT_WORKER_IDS_JSON"
_REQUIRED = (_TLS_ACK, _DSN, _STORE_ROOT, _PUBLIC_KEYS, _WORKER_IDS)
_DB_ROLE = "omnis_validation_artifact_service_login"


class ArtifactTransferRuntimeConfigurationError(ValueError):
    """Artifact ingress was enabled with incomplete or unsafe configuration."""


def _object(raw: str, name: str) -> dict[str, object]:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    try:
        value = json.loads(raw, object_pairs_hook=unique)
    except (TypeError, ValueError) as exc:
        raise ArtifactTransferRuntimeConfigurationError(
            f"{name} must be JSON without duplicate keys"
        ) from exc
    if not isinstance(value, dict) or not value:
        raise ArtifactTransferRuntimeConfigurationError(
            f"{name} must be a non-empty JSON object"
        )
    return value


def _keyring(raw: str) -> dict[str, bytes]:
    values = _object(raw, _PUBLIC_KEYS)
    result: dict[str, bytes] = {}
    for key_id, encoded in values.items():
        if (
            not isinstance(key_id, str)
            or not re.fullmatch(r"[0-9a-f]{64}", key_id)
            or not isinstance(encoded, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", encoded)
        ):
            raise ArtifactTransferRuntimeConfigurationError(
                "artifact worker public-key entry is malformed"
            )
        try:
            padded = encoded + "=" * (-len(encoded) % 4)
            key = base64.b64decode(
                padded.encode("ascii"), altchars=b"-_", validate=True
            )
        except (ValueError, UnicodeError, binascii.Error) as exc:
            raise ArtifactTransferRuntimeConfigurationError(
                "artifact worker public-key encoding is invalid"
            ) from exc
        if (
            len(key) != 32
            or base64.urlsafe_b64encode(key).decode("ascii").rstrip("=") != encoded
            or hashlib.sha256(key).hexdigest() != key_id
        ):
            raise ArtifactTransferRuntimeConfigurationError(
                "artifact worker public key does not match its key ID"
            )
        result[key_id] = key
    return result


def _private_store_path(raw: str) -> Path:
    path = Path(raw)
    if not path.is_absolute() or path == Path("/") or len(raw) > 1024:
        raise ArtifactTransferRuntimeConfigurationError(
            f"{_STORE_ROOT} must be a non-root absolute path"
        )
    current = Path("/")
    for part in path.parts[1:]:
        current = current / part
        if current.is_symlink():
            raise ArtifactTransferRuntimeConfigurationError(
                f"{_STORE_ROOT} must not contain symlink components"
            )
        if current.exists():
            if not current.is_dir():
                raise ArtifactTransferRuntimeConfigurationError(
                    f"{_STORE_ROOT} components must be directories"
                )
            mode = stat.S_IMODE(current.lstat().st_mode)
            # A sticky shared parent such as /tmp is acceptable; a directory
            # writable by other users without the sticky bit is not.
            if mode & 0o022 and not mode & stat.S_ISVTX:
                raise ArtifactTransferRuntimeConfigurationError(
                    f"{_STORE_ROOT} must not traverse group/other-writable directories"
                )
    return path


def build_artifact_transfer_router_from_env(
    environ: Mapping[str, str] | None = None,
):
    """Return the transfer router only for a complete, explicitly enabled setup.

    The database DSN must authenticate directly as the dedicated non-owner
    artifact role and require PostgreSQL TLS certificate/hostname verification.
    HTTPS termination confirmation is an operator assertion, not proof of ingress.
    """
    env = os.environ if environ is None else environ
    enabled = env.get(_ENABLED, "").strip().lower()
    present = [name for name in _REQUIRED if env.get(name)]
    if enabled not in {"", "true", "false"}:
        raise ArtifactTransferRuntimeConfigurationError(
            f"{_ENABLED} must be true or false"
        )
    if enabled != "true":
        if present:
            state = "explicitly disabled" if enabled == "false" else "missing its enable flag"
            raise ArtifactTransferRuntimeConfigurationError(
                f"artifact transfer settings are present while the endpoint is {state}"
            )
        return None

    missing = [name for name in _REQUIRED if not env.get(name, "").strip()]
    if missing:
        raise ArtifactTransferRuntimeConfigurationError(
            "artifact transfer endpoint is enabled but settings are missing: "
            + ", ".join(missing)
        )
    if env[_TLS_ACK].strip().lower() != "true":
        raise ArtifactTransferRuntimeConfigurationError(
            f"{_TLS_ACK} must be true before mounting bearer-token ingress"
        )

    dsn = env[_DSN].strip()
    try:
        parsed = urlsplit(dsn)
        query = parse_qs(parsed.query, keep_blank_values=True)
        _ = parsed.port
    except ValueError as exc:
        raise ArtifactTransferRuntimeConfigurationError(
            f"{_DSN} is malformed"
        ) from exc
    if (
        parsed.scheme not in {"postgresql", "postgres"}
        or parsed.username != _DB_ROLE
        or not parsed.hostname
        or query.get("sslmode") != ["verify-full"]
    ):
        raise ArtifactTransferRuntimeConfigurationError(
            f"{_DSN} must connect as {_DB_ROLE} with sslmode=verify-full"
        )

    public_keys = _keyring(env[_PUBLIC_KEYS])
    worker_values = _object(env[_WORKER_IDS], _WORKER_IDS)
    worker_ids: dict[str, str] = {}
    for key_id, worker_id in worker_values.items():
        if (
            not isinstance(key_id, str)
            or not re.fullmatch(r"[0-9a-f]{64}", key_id)
            or not isinstance(worker_id, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", worker_id)
        ):
            raise ArtifactTransferRuntimeConfigurationError(
                "artifact worker identity mapping is malformed"
            )
        worker_ids[key_id] = worker_id
    if set(public_keys) != set(worker_ids):
        raise ArtifactTransferRuntimeConfigurationError(
            "artifact public-key and worker-ID mappings must contain identical key IDs"
        )

    store_root = _private_store_path(env[_STORE_ROOT].strip())
    try:
        import psycopg
    except ImportError as exc:
        raise ArtifactTransferRuntimeConfigurationError(
            "psycopg is required to enable artifact transfer"
        ) from exc

    verifier = WorkerCredentialVerifier(
        trusted_public_keys=public_keys,
        trusted_worker_ids=worker_ids,
        audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    )
    authorizer = PostgresValidationArtifactAuthorizer(
        connect_factory=lambda: psycopg.connect(dsn)
    )
    store = ImmutableAttemptArtifactStore(store_root)
    mode = stat.S_IMODE(store.root.stat(follow_symlinks=False).st_mode)
    if mode & 0o077:
        raise ArtifactTransferRuntimeConfigurationError(
            f"{_STORE_ROOT} permissions must exclude group and other access"
        )
    return create_artifact_transfer_router(
        verifier=verifier,
        authorizer=authorizer,
        store=store,
        require_https=True,
    )
