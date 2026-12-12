from __future__ import annotations

import base64
import hashlib
import sys
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import omnis.validation_artifact_runtime as runtime


def configured_env(tmp_path):
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    key_id = hashlib.sha256(public).hexdigest()
    encoded = base64.urlsafe_b64encode(public).decode("ascii").rstrip("=")
    return {
        "OMNIS_VALIDATION_ARTIFACT_TRANSFER_ENABLED": "true",
        "OMNIS_VALIDATION_ARTIFACT_HTTPS_TERMINATION_CONFIRMED": "true",
        "OMNIS_VALIDATION_ARTIFACT_DATABASE_URL": (
            "postgresql://omnis_validation_artifact_service_login:secret@"
            "db.example.test:5432/omnis?sslmode=verify-full"
        ),
        "OMNIS_VALIDATION_ARTIFACT_STORE_ROOT": str(tmp_path / "private-artifacts"),
        "OMNIS_VALIDATION_ARTIFACT_WORKER_PUBLIC_KEYS_JSON": (
            '{"' + key_id + '":"' + encoded + '"}'
        ),
        "OMNIS_VALIDATION_ARTIFACT_WORKER_IDS_JSON": (
            '{"' + key_id + '":"worker-vm-17"}'
        ),
    }


def test_disabled_runtime_does_not_mount_router():
    assert runtime.build_artifact_transfer_router_from_env({}) is None


def test_enabled_runtime_requires_all_settings():
    with pytest.raises(runtime.ArtifactTransferRuntimeConfigurationError, match="settings are missing"):
        runtime.build_artifact_transfer_router_from_env({
            "OMNIS_VALIDATION_ARTIFACT_TRANSFER_ENABLED": "true"
        })


@pytest.mark.parametrize(
    "replacement",
    [
        "postgresql://omnis_app:secret@db.example.test/omnis?sslmode=verify-full",
        "postgresql://omnis_validation_artifact_service_login:secret@db.example.test/omnis?sslmode=require",
        "postgresql://omnis_validation_artifact_service_login:secret@db.example.test/omnis",
    ],
)
def test_runtime_rejects_non_dedicated_or_unverified_database_dsn(tmp_path, replacement):
    env = configured_env(tmp_path)
    env["OMNIS_VALIDATION_ARTIFACT_DATABASE_URL"] = replacement
    with pytest.raises(runtime.ArtifactTransferRuntimeConfigurationError, match="sslmode=verify-full"):
        runtime.build_artifact_transfer_router_from_env(env)


def test_runtime_requires_explicit_https_termination_acknowledgement(tmp_path):
    env = configured_env(tmp_path)
    env["OMNIS_VALIDATION_ARTIFACT_HTTPS_TERMINATION_CONFIRMED"] = "false"
    with pytest.raises(runtime.ArtifactTransferRuntimeConfigurationError, match="must be true"):
        runtime.build_artifact_transfer_router_from_env(env)


def test_runtime_rejects_key_id_mismatch(tmp_path):
    env = configured_env(tmp_path)
    env["OMNIS_VALIDATION_ARTIFACT_WORKER_IDS_JSON"] = '{"' + "0" * 64 + '":"worker-vm-17"}'
    with pytest.raises(runtime.ArtifactTransferRuntimeConfigurationError, match="identical key IDs"):
        runtime.build_artifact_transfer_router_from_env(env)


def test_runtime_mounts_https_router_only_with_private_store_and_dedicated_dsn(
    tmp_path, monkeypatch
):
    env = configured_env(tmp_path)
    connections = []
    fake_psycopg = SimpleNamespace(
        connect=lambda dsn: connections.append(dsn) or object()
    )
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    router = runtime.build_artifact_transfer_router_from_env(env)

    assert router is not None
    assert {route.path for route in router.routes} == {
        "/attempts/{attempt_id}/artifacts/{artifact_name}"
    }
    assert len(router.routes) == 2
    root = tmp_path / "private-artifacts"
    assert root.is_dir()
    assert root.stat().st_mode & 0o077 == 0
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    response = TestClient(app).get(
        "/v1/attempts/00000000-0000-0000-0000-000000000001/artifacts/snapshot.tar"
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "https_required"
    assert connections == []  # Database access is lazy until an authorized request.


def test_runtime_rejects_symlink_artifact_store_component(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "linked"
    link.symlink_to(target, target_is_directory=True)
    env = configured_env(tmp_path)
    env["OMNIS_VALIDATION_ARTIFACT_STORE_ROOT"] = str(link / "private")
    with pytest.raises(runtime.ArtifactTransferRuntimeConfigurationError, match="symlink"):
        runtime.build_artifact_transfer_router_from_env(env)


def test_runtime_rejects_group_or_other_writable_store_ancestor(tmp_path):
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir()
    unsafe.chmod(0o777)
    env = configured_env(tmp_path)
    env["OMNIS_VALIDATION_ARTIFACT_STORE_ROOT"] = str(unsafe / "private")
    with pytest.raises(runtime.ArtifactTransferRuntimeConfigurationError, match="writable directories"):
        runtime.build_artifact_transfer_router_from_env(env)
