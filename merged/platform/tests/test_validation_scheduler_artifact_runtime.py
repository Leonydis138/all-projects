from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from omnis.validation_scheduler_artifact_runtime import (
    SchedulerArtifactUploadRuntimeConfigurationError,
    build_scheduler_artifact_upload_router_from_env,
)

_ENABLED = "OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_ENABLED"
_TLS_ACK = "OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_HTTPS_TERMINATION_CONFIRMED"
_DSN = "OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_DATABASE_URL"
_STORE_ROOT = "OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_STORE_ROOT"
_PUBLIC_KEYS = "OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_PUBLIC_KEYS_JSON"
_SCHEDULER_IDS = "OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_SCHEDULER_IDS_JSON"


def _valid_env(tmp_path: Path) -> dict[str, str]:
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    key_id = hashlib.sha256(public_key).hexdigest()
    encoded = base64.urlsafe_b64encode(public_key).decode("ascii").rstrip("=")
    store_root = tmp_path / "scheduler-artifacts"
    store_root.mkdir(mode=0o700, parents=True)
    os.chmod(store_root, 0o700)
    return {
        _ENABLED: "true",
        _TLS_ACK: "true",
        _DSN: (
            "postgresql://omnis_validation_artifact_service_login:secret"
            "@db.example.test/neondb?sslmode=verify-full"
        ),
        _STORE_ROOT: str(store_root),
        _PUBLIC_KEYS: json.dumps({key_id: encoded}),
        _SCHEDULER_IDS: json.dumps({key_id: "scheduler-1"}),
    }


def test_scheduler_artifact_upload_is_disabled_without_explicit_configuration():
    assert build_scheduler_artifact_upload_router_from_env({}) is None


def test_scheduler_artifact_upload_rejects_partial_or_unacknowledged_configuration(tmp_path):
    env = _valid_env(tmp_path)
    env.pop(_TLS_ACK)
    with pytest.raises(
        SchedulerArtifactUploadRuntimeConfigurationError,
        match="settings are missing",
    ):
        build_scheduler_artifact_upload_router_from_env(env)

    env = _valid_env(tmp_path / "second")
    env[_TLS_ACK] = "false"
    with pytest.raises(
        SchedulerArtifactUploadRuntimeConfigurationError,
        match="must be true",
    ):
        build_scheduler_artifact_upload_router_from_env(env)


def test_scheduler_artifact_upload_requires_dedicated_tls_verified_database_role(tmp_path):
    env = _valid_env(tmp_path)
    env[_DSN] = (
        "postgresql://neondb_owner:secret@db.example.test/neondb"
        "?sslmode=verify-full"
    )
    with pytest.raises(
        SchedulerArtifactUploadRuntimeConfigurationError,
        match="omnis_validation_artifact_service_login",
    ):
        build_scheduler_artifact_upload_router_from_env(env)

    env = _valid_env(tmp_path / "second")
    env[_DSN] = (
        "postgresql://omnis_validation_artifact_service_login:secret"
        "@db.example.test/neondb?sslmode=require"
    )
    with pytest.raises(
        SchedulerArtifactUploadRuntimeConfigurationError,
        match="sslmode=verify-full",
    ):
        build_scheduler_artifact_upload_router_from_env(env)


def test_scheduler_artifact_upload_requires_matching_public_key_and_scheduler_maps(tmp_path):
    env = _valid_env(tmp_path)
    env[_SCHEDULER_IDS] = json.dumps({"0" * 64: "scheduler-1"})
    with pytest.raises(
        SchedulerArtifactUploadRuntimeConfigurationError,
        match="identical key IDs",
    ):
        build_scheduler_artifact_upload_router_from_env(env)


def test_scheduler_artifact_upload_rejects_group_or_world_accessible_store(tmp_path):
    env = _valid_env(tmp_path)
    os.chmod(env[_STORE_ROOT], 0o755)
    with pytest.raises(
        SchedulerArtifactUploadRuntimeConfigurationError,
        match="permissions must exclude group and other",
    ):
        build_scheduler_artifact_upload_router_from_env(env)


def test_scheduler_artifact_upload_builds_only_the_scheduler_put_route(tmp_path):
    router = build_scheduler_artifact_upload_router_from_env(_valid_env(tmp_path))
    assert router is not None
    assert len(router.routes) == 1
    route = router.routes[0]
    assert route.path == "/scheduler/attempts/{attempt_id}/artifacts/{artifact_name}"
    assert route.methods == {"PUT"}
