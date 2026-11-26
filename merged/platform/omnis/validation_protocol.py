"""Signed, execution-free protocol primitives for OMNIS validation jobs.

This module authenticates manifests and worker result envelopes. It does not
launch processes, fetch repositories, schedule jobs, or persist replay state.
Callers must supply an atomic, durable nonce-consumption function.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


DOCUMENT_SCHEMA = "omnis-signed-document-v1"
MANIFEST_SCHEMA = "omnis-validation-manifest-v1"
RESULT_SCHEMA = "omnis-validation-result-v1"
ALGORITHM = "Ed25519"
_HEX_256 = re.compile(r"^[0-9a-f]{64}$")
_NONCE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_KEY_ID = re.compile(r"^[0-9a-f]{64}$")
_PROFILE = re.compile(r"^[a-z][a-z0-9._-]{1,63}$")
_MAX_MANIFEST_LIFETIME = 900
_CLOCK_SKEW = 30


class ValidationProtocolError(ValueError):
    """A signed validation document is malformed, untrusted, or out of policy."""


def _assert_json_value(value: Any) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValidationProtocolError("non-finite JSON numbers are not accepted")
        return
    if isinstance(value, list):
        for item in value:
            _assert_json_value(item)
        return
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ValidationProtocolError("JSON object keys must be strings")
        for item in value.values():
            _assert_json_value(item)
        return
    raise ValidationProtocolError("document contains a value outside the JSON data model")


def canonical_json(value: Any) -> bytes:
    """Return deterministic UTF-8 JSON; reject values outside the JSON data model."""
    _assert_json_value(value)
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ValidationProtocolError("document is not canonicalizable JSON data") from exc


def sha256_hex(data: bytes) -> str:
    if not isinstance(data, bytes):
        raise ValidationProtocolError("digest input must be bytes")
    return hashlib.sha256(data).hexdigest()


def _decode_b64(value: Any, expected_length: int, field: str) -> bytes:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value) or len(value) > 512:
        raise ValidationProtocolError(f"{field} is malformed")
    try:
        decoded = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except Exception as exc:
        raise ValidationProtocolError(f"{field} is malformed") from exc
    if len(decoded) != expected_length:
        raise ValidationProtocolError(f"{field} has an invalid length")
    return decoded


def _private_key(raw: bytes) -> Ed25519PrivateKey:
    if not isinstance(raw, bytes) or len(raw) != 32:
        raise ValidationProtocolError("Ed25519 private key must be 32 raw bytes")
    try:
        return Ed25519PrivateKey.from_private_bytes(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationProtocolError("Ed25519 private key is invalid") from exc


def public_key_bytes(private_key: Ed25519PrivateKey | bytes) -> bytes:
    key = _private_key(private_key) if isinstance(private_key, bytes) else private_key
    if not isinstance(key, Ed25519PrivateKey):
        raise ValidationProtocolError("private key must be an Ed25519 key")
    return key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


def key_id_for_public_key(raw_public_key: bytes) -> str:
    if not isinstance(raw_public_key, bytes) or len(raw_public_key) != 32:
        raise ValidationProtocolError("Ed25519 public key must be 32 raw bytes")
    return sha256_hex(raw_public_key)


def sign_document(payload: dict[str, Any], private_key: Ed25519PrivateKey | bytes,
                  *, purpose: str) -> dict[str, Any]:
    """Sign a payload with an Ed25519 key; public keys are distributed out of band."""
    if not isinstance(payload, dict) or not isinstance(purpose, str) or not purpose or len(purpose) > 80:
        raise ValidationProtocolError("payload and purpose are required")
    key = _private_key(private_key) if isinstance(private_key, bytes) else private_key
    if not isinstance(key, Ed25519PrivateKey):
        raise ValidationProtocolError("private key must be an Ed25519 key")
    pub = public_key_bytes(key)
    key_id = key_id_for_public_key(pub)
    signed_body = {
        "schema": DOCUMENT_SCHEMA,
        "purpose": purpose,
        "payload": payload,
    }
    signature = key.sign(canonical_json(signed_body))
    return {
        **signed_body,
        "algorithm": ALGORITHM,
        "key_id": key_id,
        "signature_b64": base64.urlsafe_b64encode(signature).decode("ascii").rstrip("="),
    }


def verify_document(document: dict[str, Any], trusted_keys: Mapping[str, bytes],
                    *, expected_purpose: str) -> dict[str, Any]:
    """Verify against an out-of-band keyring; never trust a key embedded in a document."""
    if not isinstance(document, dict) or set(document) != {
        "schema", "purpose", "payload", "algorithm", "key_id", "signature_b64"
    }:
        raise ValidationProtocolError("signed document has an invalid envelope")
    if document["schema"] != DOCUMENT_SCHEMA or document["purpose"] != expected_purpose:
        raise ValidationProtocolError("signed document schema or purpose is not accepted")
    if document["algorithm"] != ALGORITHM:
        raise ValidationProtocolError("signature algorithm is not accepted")
    key_id = document["key_id"]
    if not isinstance(key_id, str) or not _KEY_ID.fullmatch(key_id):
        raise ValidationProtocolError("signing key identifier is malformed")
    if not isinstance(trusted_keys, Mapping):
        raise ValidationProtocolError("trusted keyring is required")
    raw_public_key = trusted_keys.get(key_id)
    if not isinstance(raw_public_key, bytes) or len(raw_public_key) != 32:
        raise ValidationProtocolError("signing key is not in the trusted keyring")
    if key_id_for_public_key(raw_public_key) != key_id:
        raise ValidationProtocolError("trusted keyring entry does not match its identifier")
    signature = _decode_b64(document["signature_b64"], 64, "signature")
    payload = document["payload"]
    if not isinstance(payload, dict):
        raise ValidationProtocolError("signed payload must be an object")
    signed_body = {
        "schema": DOCUMENT_SCHEMA,
        "purpose": expected_purpose,
        "payload": payload,
    }
    try:
        Ed25519PublicKey.from_public_bytes(raw_public_key).verify(
            signature, canonical_json(signed_body)
        )
    except InvalidSignature as exc:
        raise ValidationProtocolError("document signature verification failed") from exc
    return payload


def _timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise ValidationProtocolError(f"{field} must be an ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValidationProtocolError(f"{field} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValidationProtocolError(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _uuid(value: Any, field: str) -> None:
    if not isinstance(value, str):
        raise ValidationProtocolError(f"{field} must be a UUID")
    try:
        if str(UUID(value)) != value:
            raise ValueError("non-canonical UUID")
    except (ValueError, AttributeError) as exc:
        raise ValidationProtocolError(f"{field} must be a canonical UUID") from exc


def _digest(value: Any, field: str) -> None:
    if not isinstance(value, str) or not _HEX_256.fullmatch(value):
        raise ValidationProtocolError(f"{field} must be a lowercase SHA-256 digest")


def validate_manifest(payload: dict[str, Any]) -> dict[str, Any]:
    required = {
        "schema", "attempt_id", "tenant_id", "job_id", "proposal_sha256",
        "patch_sha256", "repository", "base_commit_sha", "source_tree_sha256",
        "profile_id", "profile_version", "image_digest", "command_sha256",
        "issued_at", "expires_at", "audience", "nonce",
    }
    if not isinstance(payload, dict) or set(payload) != required:
        raise ValidationProtocolError("manifest fields do not match the protocol schema")
    if payload["schema"] != MANIFEST_SCHEMA:
        raise ValidationProtocolError("manifest schema is not supported")
    for field in ("attempt_id", "tenant_id", "job_id"):
        _uuid(payload[field], field)
    for field in ("proposal_sha256", "patch_sha256", "source_tree_sha256", "command_sha256"):
        _digest(payload[field], field)
    if not isinstance(payload["repository"], str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", payload["repository"]
    ):
        raise ValidationProtocolError("repository must use owner/name format")
    if not isinstance(payload["base_commit_sha"], str) or not re.fullmatch(
        r"[0-9a-f]{40}|[0-9a-f]{64}", payload["base_commit_sha"]
    ):
        raise ValidationProtocolError("base_commit_sha must be an immutable Git object ID")
    if not isinstance(payload["profile_id"], str) or not _PROFILE.fullmatch(payload["profile_id"]):
        raise ValidationProtocolError("profile_id is invalid")
    if not isinstance(payload["profile_version"], str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._+-]{0,39}", payload["profile_version"]
    ):
        raise ValidationProtocolError("profile_version is invalid")
    if not isinstance(payload["image_digest"], str) or not re.fullmatch(
        r"sha256:[0-9a-f]{64}", payload["image_digest"]
    ):
        raise ValidationProtocolError("image_digest must be a pinned sha256 image digest")
    if not isinstance(payload["audience"], str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", payload["audience"]
    ):
        raise ValidationProtocolError("audience is invalid")
    if not isinstance(payload["nonce"], str) or not _NONCE.fullmatch(payload["nonce"]):
        raise ValidationProtocolError("nonce must be a high-entropy URL-safe value")
    _timestamp(payload["issued_at"], "issued_at")
    _timestamp(payload["expires_at"], "expires_at")
    return payload


def verify_manifest_signature(
    document: dict[str, Any],
    trusted_scheduler_keys: Mapping[str, bytes],
    *,
    expected_audience: str,
    allowed_profiles: Mapping[str, Mapping[str, str]],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify a scheduler manifest without requiring worker-side database access.

    The scheduler must consume the durable nonce before publishing the manifest
    to the queue. Workers verify this signed, worker-targeted dispatch envelope
    but never receive a database credential or nonce-registry connection.
    """
    payload = verify_document(
        document, trusted_scheduler_keys, expected_purpose="omnis-validation-manifest"
    )
    validate_manifest(payload)
    if not isinstance(allowed_profiles, Mapping):
        raise ValidationProtocolError("server-owned execution profile registry is required")
    profile = allowed_profiles.get(payload["profile_id"])
    if not isinstance(profile, Mapping) or any(
        profile.get(field) != payload[field]
        for field in ("profile_version", "image_digest", "command_sha256")
    ):
        raise ValidationProtocolError("manifest execution profile is not in the worker allowlist")
    if not isinstance(expected_audience, str) or payload["audience"] != expected_audience:
        raise ValidationProtocolError("manifest audience does not match this worker")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValidationProtocolError("verification clock must be timezone-aware")
    current = current.astimezone(timezone.utc)
    issued = _timestamp(payload["issued_at"], "issued_at")
    expires = _timestamp(payload["expires_at"], "expires_at")
    if issued > current + timedelta(seconds=_CLOCK_SKEW):
        raise ValidationProtocolError("manifest was issued in the future")
    if expires <= current:
        raise ValidationProtocolError("manifest has expired")
    if expires <= issued or expires - issued > timedelta(seconds=_MAX_MANIFEST_LIFETIME):
        raise ValidationProtocolError("manifest lifetime exceeds policy")
    return payload


def verify_manifest(
    document: dict[str, Any],
    trusted_scheduler_keys: Mapping[str, bytes],
    *,
    expected_audience: str,
    allowed_profiles: Mapping[str, Mapping[str, str]],
    consume_nonce: Callable[[str, datetime], bool],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify a scheduler manifest and atomically consume its one-time nonce.

    This is the scheduler-side dispatch operation. The durable nonce must be
    consumed before the signed manifest is published to a worker queue.
    """
    payload = verify_manifest_signature(
        document,
        trusted_scheduler_keys,
        expected_audience=expected_audience,
        allowed_profiles=allowed_profiles,
        now=now,
    )
    if not callable(consume_nonce):
        raise ValidationProtocolError("durable nonce-consumption callback is required")
    expires = _timestamp(payload["expires_at"], "expires_at")
    try:
        consumed = consume_nonce(payload["nonce"], expires)
    except Exception as exc:
        raise ValidationProtocolError("nonce registry is unavailable") from exc
    if consumed is not True:
        raise ValidationProtocolError("manifest nonce was already consumed or rejected")
    return payload


def validate_result(payload: dict[str, Any]) -> dict[str, Any]:
    required = {
        "schema", "attempt_id", "manifest_sha256", "worker_id", "profile_id",
        "image_digest", "command_sha256", "started_at", "completed_at",
        "status", "exit_code", "stdout_sha256", "stderr_sha256",
        "cleanup_verified",
    }
    if not isinstance(payload, dict) or set(payload) != required:
        raise ValidationProtocolError("result fields do not match the protocol schema")
    if payload["schema"] != RESULT_SCHEMA:
        raise ValidationProtocolError("result schema is not supported")
    _uuid(payload["attempt_id"], "attempt_id")
    for field in ("manifest_sha256", "command_sha256", "stdout_sha256", "stderr_sha256"):
        _digest(payload[field], field)
    if not isinstance(payload["worker_id"], str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", payload["worker_id"]
    ):
        raise ValidationProtocolError("worker_id is invalid")
    if not isinstance(payload["profile_id"], str) or not _PROFILE.fullmatch(payload["profile_id"]):
        raise ValidationProtocolError("profile_id is invalid")
    if not isinstance(payload["image_digest"], str) or not re.fullmatch(
        r"sha256:[0-9a-f]{64}", payload["image_digest"]
    ):
        raise ValidationProtocolError("image_digest is invalid")
    started = _timestamp(payload["started_at"], "started_at")
    completed = _timestamp(payload["completed_at"], "completed_at")
    if completed < started:
        raise ValidationProtocolError("completed_at precedes started_at")
    if payload["status"] not in {"passed", "failed", "blocked", "cancelled", "timed_out", "infrastructure_error"}:
        raise ValidationProtocolError("result status is not supported")
    code = payload["exit_code"]
    if code is not None and (isinstance(code, bool) or not isinstance(code, int) or not -255 <= code <= 255):
        raise ValidationProtocolError("exit_code must be null or an integer from -255 to 255")
    if not isinstance(payload["cleanup_verified"], bool):
        raise ValidationProtocolError("cleanup_verified must be a boolean")
    if payload["status"] == "passed" and (code != 0 or not payload["cleanup_verified"]):
        raise ValidationProtocolError("a passing result requires exit code zero and verified cleanup")
    return payload


def verify_result(document: dict[str, Any], trusted_worker_keys: Mapping[str, bytes],
                  *, manifest_document: dict[str, Any],
                  trusted_scheduler_keys: Mapping[str, bytes],
                  trusted_worker_ids: Mapping[str, str],
                  expected_audience: str | Mapping[str, str],
                  allowed_profiles: Mapping[str, Mapping[str, str]]) -> dict[str, Any]:
    """Verify both signatures and bind the worker result to the exact scheduler manifest."""
    manifest_payload = verify_document(
        manifest_document, trusted_scheduler_keys,
        expected_purpose="omnis-validation-manifest",
    )
    validate_manifest(manifest_payload)
    if not isinstance(trusted_worker_ids, Mapping):
        raise ValidationProtocolError("trusted worker identity registry is required")
    trusted_worker_id = trusted_worker_ids.get(document.get("key_id"))
    if not isinstance(trusted_worker_id, str) or not trusted_worker_id:
        raise ValidationProtocolError("worker signing key has no trusted worker identity")
    if isinstance(expected_audience, Mapping):
        target_audience = expected_audience.get(document.get("key_id"))
        if target_audience != trusted_worker_id:
            raise ValidationProtocolError("trusted worker audience does not match the signing identity")
    else:
        target_audience = expected_audience
    if not isinstance(target_audience, str) or manifest_payload["audience"] != target_audience:
        raise ValidationProtocolError("manifest audience does not match the evidence collector")
    profile = allowed_profiles.get(manifest_payload["profile_id"]) if isinstance(allowed_profiles, Mapping) else None
    if not isinstance(profile, Mapping) or any(
        profile.get(field) != manifest_payload[field]
        for field in ("profile_version", "image_digest", "command_sha256")
    ):
        raise ValidationProtocolError("manifest execution profile is not in the collector allowlist")
    result = verify_document(
        document, trusted_worker_keys, expected_purpose="omnis-validation-result"
    )
    validate_result(result)
    if trusted_worker_id != result["worker_id"]:
        raise ValidationProtocolError("worker identity does not match the signing key")
    if result["attempt_id"] != manifest_payload["attempt_id"]:
        raise ValidationProtocolError("result attempt_id differs from the signed manifest")
    issued = _timestamp(manifest_payload["issued_at"], "issued_at")
    expires = _timestamp(manifest_payload["expires_at"], "expires_at")
    if expires <= issued or expires - issued > timedelta(seconds=_MAX_MANIFEST_LIFETIME):
        raise ValidationProtocolError("manifest lifetime exceeds policy")
    started = _timestamp(result["started_at"], "started_at")
    completed = _timestamp(result["completed_at"], "completed_at")
    if started < issued - timedelta(seconds=_CLOCK_SKEW) or completed > expires + timedelta(seconds=_CLOCK_SKEW):
        raise ValidationProtocolError("result timestamps fall outside the signed manifest lifetime")
    expected_manifest_digest = sha256_hex(canonical_json(manifest_document))
    if result["manifest_sha256"] != expected_manifest_digest:
        raise ValidationProtocolError("result does not bind to the supplied manifest digest")
    for field in ("attempt_id", "profile_id", "image_digest", "command_sha256"):
        if result[field] != manifest_payload[field]:
            raise ValidationProtocolError(f"result {field} differs from the signed manifest")
    return result
