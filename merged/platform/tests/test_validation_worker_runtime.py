"""Tests for fail-closed production wiring of the worker claim endpoint."""
from __future__ import annotations

import base64
import json
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
from omnis.validation_worker_runtime import (
    WorkerClaimRuntimeConfigurationError,
    build_worker_claim_router_from_env,
    build_circleci_worker_claim_router_from_env,
)
from omnis.validation_worker_credentials import issue_worker_credential


def configured_env():
    key = Ed25519PrivateKey.generate()
    public = public_key_bytes(key)
    key_id = key_id_for_public_key(public)
    worker_id = "worker-vm-runtime-test"
    env = {
        "OMNIS_VALIDATION_WORKER_CLAIM_ENABLED": "true",
        "OMNIS_VALIDATION_WORKER_HTTPS_TERMINATION_CONFIRMED": "true",
        "OMNIS_VALIDATION_DISPATCH_DATABASE_URL": "postgresql://omnis_validation_dispatch_claim_login:secret@db.example/omnis",
        "OMNIS_VALIDATION_DISPATCH_PRINCIPAL_ID": str(uuid4()),
        "OMNIS_VALIDATION_WORKER_PUBLIC_KEYS_JSON": json.dumps({
            key_id: base64.urlsafe_b64encode(public).decode("ascii").rstrip("=")
        }),
        "OMNIS_VALIDATION_WORKER_IDS_JSON": json.dumps({key_id: worker_id}),
    }
    return env, key, worker_id


def test_worker_claim_endpoint_is_not_mounted_by_default():
    assert build_worker_claim_router_from_env({}) is None


def test_explicitly_disabled_endpoint_rejects_leftover_configuration():
    with pytest.raises(WorkerClaimRuntimeConfigurationError, match="disabled"):
        build_worker_claim_router_from_env({
            "OMNIS_VALIDATION_WORKER_CLAIM_ENABLED": "false",
            "OMNIS_VALIDATION_DISPATCH_DATABASE_URL": "postgresql://unused",
        })


def test_enabled_endpoint_fails_closed_when_configuration_is_incomplete():
    with pytest.raises(WorkerClaimRuntimeConfigurationError, match="missing"):
        build_worker_claim_router_from_env({
            "OMNIS_VALIDATION_WORKER_CLAIM_ENABLED": "true",
        })


def test_enabled_endpoint_requires_explicit_https_termination_confirmation():
    env, _, _ = configured_env()
    env["OMNIS_VALIDATION_WORKER_HTTPS_TERMINATION_CONFIRMED"] = "false"
    with pytest.raises(WorkerClaimRuntimeConfigurationError, match="HTTPS"):
        build_worker_claim_router_from_env(env)


def test_worker_claim_endpoint_rejects_plain_http_before_authentication():
    env, key, worker_id = configured_env()
    router = build_worker_claim_router_from_env(env)
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    client = TestClient(app)
    token = issue_worker_credential(worker_id=worker_id, attempt_id=str(uuid4()), private_key=key)

    response = client.post(
        "/v1/internal/validation/dispatch/claim",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "https_required"


def test_empty_worker_identity_mapping_is_rejected():
    env, _, _ = configured_env()
    env["OMNIS_VALIDATION_WORKER_IDS_JSON"] = "{}"
    with pytest.raises(WorkerClaimRuntimeConfigurationError, match="non-empty JSON object"):
        build_worker_claim_router_from_env(env)


def test_worker_keyring_and_worker_identity_mapping_must_match():
    env, _, _ = configured_env()
    env["OMNIS_VALIDATION_WORKER_IDS_JSON"] = '{"key-id-with-no-public-key": "worker-unmapped-01"}'
    with pytest.raises(WorkerClaimRuntimeConfigurationError, match="identical key IDs"):
        build_worker_claim_router_from_env(env)

@pytest.mark.parametrize(
    "setting,value",
    [
        (
            "OMNIS_VALIDATION_WORKER_PUBLIC_KEYS_JSON",
            '{"duplicate":"first","duplicate":"second"}',
        ),
        (
            "OMNIS_VALIDATION_WORKER_IDS_JSON",
            '{"duplicate":"worker-one","duplicate":"worker-two"}',
        ),
    ],
)
def test_duplicate_json_object_keys_are_rejected(setting, value):
    env, _, _ = configured_env()
    env[setting] = value
    with pytest.raises(WorkerClaimRuntimeConfigurationError, match="without duplicate keys"):
        build_worker_claim_router_from_env(env)


def test_worker_dispatch_database_must_be_separate_postgres_dsn():
    env, _, _ = configured_env()
    env["OMNIS_VALIDATION_DISPATCH_DATABASE_URL"] = "sqlite:///tmp/dispatch.db"
    with pytest.raises(WorkerClaimRuntimeConfigurationError, match="PostgreSQL DSN"):
        build_worker_claim_router_from_env(env)


def test_worker_claim_settings_without_enable_flag_fail_closed():
    env, _, _ = configured_env()
    env.pop("OMNIS_VALIDATION_WORKER_CLAIM_ENABLED")
    with pytest.raises(WorkerClaimRuntimeConfigurationError, match="missing its enable flag"):
        build_worker_claim_router_from_env(env)



def configured_circleci_env():
    key = Ed25519PrivateKey.generate()
    public = public_key_bytes(key)
    key_id = key_id_for_public_key(public)
    worker_id = "circleci-worker-runtime-test"
    env = {
        "OMNIS_CIRCLECI_WORKER_CLAIM_ENABLED": "true",
        "OMNIS_CIRCLECI_WORKER_CLAIM_HTTPS_TERMINATION_CONFIRMED": "true",
        "OMNIS_CIRCLECI_WORKER_CLAIM_DATABASE_URL": (
            "postgresql://omnis_validation_worker_claim_login:secret@db.example/omnis"
        ),
        "OMNIS_CIRCLECI_WORKER_PUBLIC_KEYS_JSON": json.dumps({
            key_id: base64.urlsafe_b64encode(public).decode("ascii").rstrip("=")
        }),
        "OMNIS_CIRCLECI_WORKER_IDS_JSON": json.dumps({key_id: worker_id}),
    }
    return env, key, worker_id


def test_circleci_worker_claim_endpoint_is_not_mounted_by_default():
    assert build_circleci_worker_claim_router_from_env({}) is None


def test_circleci_worker_claim_endpoint_rejects_incomplete_configuration():
    with pytest.raises(WorkerClaimRuntimeConfigurationError, match="settings are missing"):
        build_circleci_worker_claim_router_from_env({
            "OMNIS_CIRCLECI_WORKER_CLAIM_ENABLED": "true",
        })


def test_circleci_worker_claim_endpoint_requires_dedicated_login_role():
    env, _, _ = configured_circleci_env()
    env["OMNIS_CIRCLECI_WORKER_CLAIM_DATABASE_URL"] = (
        "postgresql://omnis_app:secret@db.example/omnis"
    )
    with pytest.raises(WorkerClaimRuntimeConfigurationError, match="dedicated omnis_validation_worker_claim_login"):
        build_circleci_worker_claim_router_from_env(env)


def test_circleci_worker_claim_endpoint_mounts_only_its_dedicated_route():
    env, _, _ = configured_circleci_env()
    router = build_circleci_worker_claim_router_from_env(env)
    paths = {route.path for route in router.routes}
    assert paths == {"/internal/validation/circleci/dispatch/claim"}


def test_circleci_worker_claim_endpoint_requires_https_before_authentication():
    env, key, worker_id = configured_circleci_env()
    router = build_circleci_worker_claim_router_from_env(env)
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    client = TestClient(app)
    token = issue_worker_credential(
        worker_id=worker_id, attempt_id=str(uuid4()), private_key=key
    )
    response = client.post(
        "/v1/internal/validation/circleci/dispatch/claim",
        json={"attempt_id": str(uuid4())},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "https_required"


def test_worker_dispatch_database_requires_dedicated_dispatch_claim_login():
    env, _, _ = configured_env()
    env["OMNIS_VALIDATION_DISPATCH_DATABASE_URL"] = (
        "postgresql://neondb_owner:secret@db.example/omnis"
    )
    with pytest.raises(WorkerClaimRuntimeConfigurationError, match="omnis_validation_dispatch_claim_login"):
        build_worker_claim_router_from_env(env)
