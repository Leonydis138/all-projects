"""Fail-closed wiring for the scheduler-only artifact upload ingress."""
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

from .validation_artifact_service import ImmutableAttemptArtifactStore
from .validation_scheduler_artifact_service import (
    PostgresSchedulerArtifactUploadAuthorizer,
    create_scheduler_artifact_upload_router,
)
from .validation_scheduler_artifact_credentials import SchedulerArtifactUploadCredentialVerifier

_ENABLED = "OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_ENABLED"
_TLS_ACK = "OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_HTTPS_TERMINATION_CONFIRMED"
_DSN = "OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_DATABASE_URL"
_STORE_ROOT = "OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_STORE_ROOT"
_PUBLIC_KEYS = "OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_PUBLIC_KEYS_JSON"
_SCHEDULER_IDS = "OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_SCHEDULER_IDS_JSON"
_REQUIRED = (_TLS_ACK, _DSN, _STORE_ROOT, _PUBLIC_KEYS, _SCHEDULER_IDS)
_DB_ROLE = "omnis_validation_artifact_service_login"
_IDENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


class SchedulerArtifactUploadRuntimeConfigurationError(ValueError):
    """Scheduler artifact ingress was enabled with incomplete or unsafe settings."""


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
        raise SchedulerArtifactUploadRuntimeConfigurationError(
            f"{name} must be valid JSON without duplicate keys"
        ) from exc
    if not isinstance(value, dict) or not value:
        raise SchedulerArtifactUploadRuntimeConfigurationError(
            f"{name} must be a non-empty JSON object"
        )
    return value


def _public_keys(raw: str) -> dict[str, bytes]:
    values = _object(raw, _PUBLIC_KEYS)
    result: dict[str, bytes] = {}
    for key_id, encoded in values.items():
        if (
            not isinstance(key_id, str)
            or not re.fullmatch(r"[0-9a-f]{64}", key_id)
            or not isinstance(encoded, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", encoded)
        ):
            raise SchedulerArtifactUploadRuntimeConfigurationError(
                "scheduler artifact public-key entry is malformed"
            )
        try:
            padded = encoded + "=" * (-len(encoded) % 4)
            key = base64.b64decode(
                padded.encode("ascii"), altchars=b"-_", validate=True
            )
        except (ValueError, UnicodeError, binascii.Error) as exc:
            raise SchedulerArtifactUploadRuntimeConfigurationError(
                "scheduler artifact public-key encoding is invalid"
            ) from exc
        if (
            len(key) != 32
            or base64.urlsafe_b64encode(key).decode("ascii").rstrip("=") != encoded
            or hashlib.sha256(key).hexdigest() != key_id
        ):
            raise SchedulerArtifactUploadRuntimeConfigurationError(
                "scheduler artifact public key does not match its key ID"
            )
        result[key_id] = key
    return result


def _scheduler_ids(raw: str) -> dict[str, str]:
    values = _object(raw, _SCHEDULER_IDS)
    result: dict[str, str] = {}
    for key_id, scheduler_id in values.items():
        if (
            not isinstance(key_id, str)
            or not re.fullmatch(r"[0-9a-f]{64}", key_id)
            or not isinstance(scheduler_id, str)
            or not _IDENTITY.fullmatch(scheduler_id)
        ):
            raise SchedulerArtifactUploadRuntimeConfigurationError(
                "scheduler artifact scheduler-ID mapping is malformed"
            )
        result[key_id] = scheduler_id
    return result


def _private_store_path(raw: str) -> Path:
    path = Path(raw)
    if not path.is_absolute() or path == Path("/") or len(raw) > 1024:
        raise SchedulerArtifactUploadRuntimeConfigurationError(
            f"{_STORE_ROOT} must be a non-root absolute path"
        )
    current = Path("/")
    for part in path.parts[1:]:
        current = current / part
        if current.is_symlink():
            raise SchedulerArtifactUploadRuntimeConfigurationError(
                f"{_STORE_ROOT} must not contain symlink components"
            )
        if current.exists():
            if not current.is_dir():
                raise SchedulerArtifactUploadRuntimeConfigurationError(
                    f"{_STORE_ROOT} components must be directories"
                )
            mode = stat.S_IMODE(current.lstat().st_mode)
            if mode & 0o022 and not mode & stat.S_ISVTX:
                raise SchedulerArtifactUploadRuntimeConfigurationError(
                    f"{_STORE_ROOT} must not traverse group/other-writable directories"
                )
    return path


def build_scheduler_artifact_upload_router_from_env(
    environ: Mapping[str, str] | None = None,
):
    """Mount scheduler-only artifact ingress only with complete explicit settings."""
    env = os.environ if environ is None else environ
    enabled = env.get(_ENABLED, "").strip().lower()
    present = [name for name in _REQUIRED if env.get(name)]
    if enabled not in {"", "true", "false"}:
        raise SchedulerArtifactUploadRuntimeConfigurationError(
            f"{_ENABLED} must be true or false"
        )
    if enabled != "true":
        if present:
            state = "explicitly disabled" if enabled == "false" else "missing its enable flag"
            raise SchedulerArtifactUploadRuntimeConfigurationError(
                f"scheduler artifact settings are present while ingress is {state}"
            )
        return None

    missing = [name for name in _REQUIRED if not env.get(name, "").strip()]
    if missing:
        raise SchedulerArtifactUploadRuntimeConfigurationError(
            "scheduler artifact ingress is enabled but settings are missing: "
            + ", ".join(missing)
        )
    if env[_TLS_ACK].strip().lower() != "true":
        raise SchedulerArtifactUploadRuntimeConfigurationError(
            f"{_TLS_ACK} must be true before mounting bearer-token ingress"
        )

    dsn = env[_DSN].strip()
    try:
        parsed = urlsplit(dsn)
        query = parse_qs(parsed.query, keep_blank_values=True)
        _ = parsed.port
    except ValueError as exc:
        raise SchedulerArtifactUploadRuntimeConfigurationError(
            f"{_DSN} is malformed"
        ) from exc
    if (
        parsed.scheme not in {"postgresql", "postgres"}
        or parsed.username != _DB_ROLE
        or not parsed.hostname
        or query.get("sslmode") != ["verify-full"]
    ):
        raise SchedulerArtifactUploadRuntimeConfigurationError(
            f"{_DSN} must connect as {_DB_ROLE} with sslmode=verify-full"
        )

    public_keys = _public_keys(env[_PUBLIC_KEYS])
    scheduler_ids = _scheduler_ids(env[_SCHEDULER_IDS])
    if set(public_keys) != set(scheduler_ids):
        raise SchedulerArtifactUploadRuntimeConfigurationError(
            "scheduler public-key and scheduler-ID mappings must contain identical key IDs"
        )

    store_root = _private_store_path(env[_STORE_ROOT].strip())
    try:
        import psycopg
    except ImportError as exc:
        raise SchedulerArtifactUploadRuntimeConfigurationError(
            "psycopg is required to enable scheduler artifact ingress"
        ) from exc

    verifier = SchedulerArtifactUploadCredentialVerifier(
        trusted_public_keys=public_keys,
        trusted_scheduler_ids=scheduler_ids,
    )
    authorizer = PostgresSchedulerArtifactUploadAuthorizer(
        connect_factory=lambda: psycopg.connect(dsn)
    )
    store = ImmutableAttemptArtifactStore(store_root)
    mode = stat.S_IMODE(store.root.stat(follow_symlinks=False).st_mode)
    if mode & 0o077:
        raise SchedulerArtifactUploadRuntimeConfigurationError(
            f"{_STORE_ROOT} permissions must exclude group and other access"
        )
    return create_scheduler_artifact_upload_router(
        verifier=verifier,
        authorizer=authorizer,
        store=store,
        require_https=True,
    )
