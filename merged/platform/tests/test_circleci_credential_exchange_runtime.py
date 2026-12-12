from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

import omnis.circleci_credential_exchange_runtime as runtime
from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
from omnis.validation_worker_credentials import (
    WORKER_CREDENTIAL_AUDIENCE,
    WorkerCredentialVerifier,
)


TENANT = str(uuid4())
PRINCIPAL = str(uuid4())
ORGANIZATION = str(uuid4())
PROJECT = str(uuid4())
PIPELINE_DEFINITION = str(uuid4())
WORKFLOW = str(uuid4())
JOB = str(uuid4())
ATTEMPT = str(uuid4())
WORKER = "circleci-worker-runtime-01"
TRANSPORT_SECRET = "t" * 48


def _seed(key):
    return base64.urlsafe_b64encode(
        key.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
    ).decode("ascii").rstrip("=")


def configured_env():
    key = Ed25519PrivateKey.generate()
    public_key = public_key_bytes(key)
    key_id = key_id_for_public_key(public_key)
    encoded_public_key = base64.urlsafe_b64encode(public_key).decode("ascii").rstrip("=")
    return {
        "OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_ENABLED": "true",
        "OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_HTTPS_TERMINATION_CONFIRMED": "true",
        "OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_TRANSPORT_SECRET": TRANSPORT_SECRET,
        "OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_DATABASE_URL": (
            "postgresql://omnis_validation_circleci_exchange_login:secret@db.example/omnis"
        ),
        "OMNIS_CIRCLECI_ORGANIZATION_ID": ORGANIZATION,
        "OMNIS_CIRCLECI_PROJECT_ID": PROJECT,
        "OMNIS_CIRCLECI_PIPELINE_DEFINITION_ID": PIPELINE_DEFINITION,
        "OMNIS_CIRCLECI_PROJECT_SLUG": "gh/Leonydis138/all-projects",
        "OMNIS_CIRCLECI_CHECKOUT_SOURCE": "github.com/Leonydis138/all-projects",
        "OMNIS_CIRCLECI_CHECKOUT_REF": "refs/heads/main",
        "OMNIS_CIRCLECI_CONFIG_SOURCE": "github.com/Leonydis138/all-projects",
        "OMNIS_CIRCLECI_CONFIG_REF": "refs/heads/main",
        "OMNIS_CIRCLECI_WORKER_ID": WORKER,
        "OMNIS_CIRCLECI_WORKER_JOB_NAME": "omnis-validation-attempt",
        "OMNIS_CIRCLECI_READ_API_TOKEN": "circleci-read-token",
        "OMNIS_CIRCLECI_WORKER_CREDENTIAL_PRIVATE_KEY_B64": _seed(key),
        "OMNIS_CIRCLECI_WORKER_PUBLIC_KEYS_JSON": json.dumps({key_id: encoded_public_key}),
        "OMNIS_CIRCLECI_WORKER_IDS_JSON": json.dumps({key_id: WORKER}),
    }, key


class FakeOIDCVerifier:
    token_version = "v3"
    allowed_checkout_ref = "refs/heads/main"
    allowed_config_source = "github.com/Leonydis138/all-projects"
    allowed_config_ref = "refs/heads/main"

    def verify(self, token):
        assert token == "signed-circleci-oidc-token"
        return SimpleNamespace(
            project_id=PROJECT,
            workflow_id=WORKFLOW,
            job_id=JOB,
            token_version="v3",
        )


class FakeScopeResolver:
    def __init__(self, *, connect_factory):
        self.connect_factory = connect_factory

    def resolve(self, *, attempt_id, project_id, project_slug, pipeline_definition_id, worker_id):
        assert attempt_id == ATTEMPT
        assert project_id == PROJECT
        assert project_slug == "gh/Leonydis138/all-projects"
        assert pipeline_definition_id == PIPELINE_DEFINITION
        assert worker_id == WORKER
        return {"tenant_id": TENANT, "principal_id": PRINCIPAL}


class FakeAuthorizer:
    def __init__(self, **kwargs):
        self.tenant_id = kwargs["tenant_id"]
        self.principal_id = kwargs["principal_id"]

    def __call__(self, identity, attempt_id):
        assert self.tenant_id == TENANT
        assert self.principal_id == PRINCIPAL
        assert identity.project_id == PROJECT
        assert attempt_id == ATTEMPT
        return WORKER


def _patch_runtime(monkeypatch):
    monkeypatch.setattr(runtime, "CircleCIOIDCVerifier", lambda **_kwargs: FakeOIDCVerifier())
    monkeypatch.setattr(runtime, "CircleCIAPIv2Reader", lambda **_kwargs: object())
    monkeypatch.setattr(
        runtime, "PostgresCircleCIScopeResolver",
        lambda **kwargs: FakeScopeResolver(**kwargs),
    )
    monkeypatch.setattr(
        runtime, "PostgresCircleCIAttemptAuthorizer",
        lambda **_kwargs: FakeAuthorizer(),
    )


def test_exchange_runtime_is_disabled_by_default():
    assert runtime.build_circleci_credential_exchange_router_from_env({}) is None


def test_enabled_exchange_requires_complete_configuration():
    with pytest.raises(runtime.CircleCICredentialExchangeRuntimeConfigurationError, match="settings are missing"):
        runtime.build_circleci_credential_exchange_router_from_env({
            "OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_ENABLED": "true"
        })


def test_exchange_requires_the_function_only_exchange_login_role():
    env, _ = configured_env()
    env["OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_DATABASE_URL"] = (
        "postgresql://neondb_owner:secret@db.example/omnis"
    )
    with pytest.raises(runtime.CircleCICredentialExchangeRuntimeConfigurationError, match="omnis_validation_circleci_exchange_login"):
        runtime.build_circleci_credential_exchange_router_from_env(env)


def test_exchange_rejects_signing_key_not_present_in_claim_keyring():
    env, _ = configured_env()
    env["OMNIS_CIRCLECI_WORKER_IDS_JSON"] = "{}"
    with pytest.raises(runtime.CircleCICredentialExchangeRuntimeConfigurationError, match="claim-route public key"):
        runtime.build_circleci_credential_exchange_router_from_env(env)


def test_exchange_requires_explicit_https_termination_confirmation():
    env, _ = configured_env()
    env["OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_HTTPS_TERMINATION_CONFIRMED"] = "false"
    with pytest.raises(runtime.CircleCICredentialExchangeRuntimeConfigurationError, match="must be true"):
        runtime.build_circleci_credential_exchange_router_from_env(env)


def test_exchange_mounts_only_the_pinned_credential_route(monkeypatch):
    env, _ = configured_env()
    _patch_runtime(monkeypatch)
    router = runtime.build_circleci_credential_exchange_router_from_env(env)
    assert {route.path for route in router.routes} == {
        "/internal/validation/circleci/credential"
    }


def test_exchange_authenticates_transport_and_issues_attempt_bound_worker_credential(monkeypatch):
    env, signing_key = configured_env()
    _patch_runtime(monkeypatch)
    router = runtime.build_circleci_credential_exchange_router_from_env(env)
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    client = TestClient(app, base_url="https://testserver")

    response = client.post(
        "/v1/internal/validation/circleci/credential",
        json={"attempt_id": ATTEMPT},
        headers={
            "Authorization": "Bearer signed-circleci-oidc-token",
            "X-Omnis-CircleCI-Exchange-Key": TRANSPORT_SECRET,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["token_type"] == "Bearer"
    assert payload["expires_in"] == 120
    public_key = public_key_bytes(signing_key)
    key_id = key_id_for_public_key(public_key)
    verifier = WorkerCredentialVerifier(
        trusted_public_keys={key_id: public_key},
        trusted_worker_ids={key_id: WORKER},
        audience=WORKER_CREDENTIAL_AUDIENCE,
    )
    assert verifier.verify(
        payload["credential"], expected_attempt_id=ATTEMPT
    ) == WORKER


def test_exchange_rejects_missing_transport_secret_before_attempt_authorization(monkeypatch):
    env, _ = configured_env()
    _patch_runtime(monkeypatch)
    router = runtime.build_circleci_credential_exchange_router_from_env(env)
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    response = TestClient(app, base_url="https://testserver").post(
        "/v1/internal/validation/circleci/credential",
        json={"attempt_id": ATTEMPT},
        headers={"Authorization": "Bearer signed-circleci-oidc-token"},
    )
    assert response.status_code == 401
    assert response.json() == {"detail": "exchange_transport_not_authorized"}


def test_runtime_rejects_noncanonical_checkout_and_config_sources(monkeypatch):
    _patch_runtime(monkeypatch)
    env = configured_env()
    env["OMNIS_CIRCLECI_CHECKOUT_SOURCE"] = "attacker.example/owner/repo"
    with pytest.raises(runtime.CircleCICredentialExchangeRuntimeConfigurationError, match="source"):
        runtime.build_circleci_credential_exchange_router_from_env(env)
