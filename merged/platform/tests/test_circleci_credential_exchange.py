from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnis.circleci_oidc import CircleCIOIDCError
from omnis.circleci_credential_exchange import (
    CircleCICredentialRouteConfigurationError,
    create_circleci_credential_exchange_router,
)
from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
from omnis.validation_worker_credentials import (
    WORKER_CREDENTIAL_AUDIENCE,
    WorkerCredentialVerifier,
)

TENANT = str(uuid4())
PRINCIPAL = str(uuid4())
ATTEMPT = str(uuid4())
WORKER = "circleci-worker-01"


class FakeOIDCVerifier:
    token_version = "v3"
    allowed_checkout_ref = "refs/heads/main"
    allowed_config_source = "github.com/Leonydis138/all-projects"
    allowed_config_ref = "refs/heads/main"

    def __init__(self):
        self.tokens = []

    def verify(self, token):
        self.tokens.append(token)
        if token != "signed-circleci-oidc-token":
            raise CircleCIOIDCError("invalid")
        return SimpleNamespace(
            project_id=str(uuid4()),
            workflow_id=str(uuid4()),
            job_id=str(uuid4()),
            token_version="v3",
        )


def build_app(*, resolver=None, authorizer_factory=None, verifier=None):
    signing_key = Ed25519PrivateKey.generate()
    public_key = public_key_bytes(signing_key)
    key_id = key_id_for_public_key(public_key)
    credential_verifier = WorkerCredentialVerifier(
        trusted_public_keys={key_id: public_key},
        trusted_worker_ids={key_id: WORKER},
        audience=WORKER_CREDENTIAL_AUDIENCE,
    )
    scope_calls = []
    authorizer_calls = []

    async def default_resolver(request):
        identity = request.state.circleci_identity
        assert request.state.circleci_attempt_id == ATTEMPT
        assert identity.token_version == "v3"
        scope_calls.append((request.state.circleci_attempt_id, identity.token_version))
        return {"tenant_id": TENANT, "principal_id": PRINCIPAL}

    def default_authorizer_factory(tenant_id, principal_id):
        authorizer_calls.append((tenant_id, principal_id))

        def authorize(identity, attempt_id):
            authorizer_calls.append((identity.project_id, attempt_id))
            return WORKER

        return authorize

    app = FastAPI()
    app.include_router(create_circleci_credential_exchange_router(
        verifier=verifier or FakeOIDCVerifier(),
        resolve_scope=resolver or default_resolver,
        authorizer_factory=authorizer_factory or default_authorizer_factory,
        worker_signing_private_key=signing_key,
    ))
    return app, credential_verifier, scope_calls, authorizer_calls


def post(client, *, body=None, token="signed-circleci-oidc-token", headers=None):
    request_headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    request_headers.update(headers or {})
    return client.post(
        "/internal/validation/circleci/credential",
        json=body if body is not None else {"attempt_id": ATTEMPT},
        headers=request_headers,
    )


def test_exchange_returns_short_lived_attempt_bound_worker_credential():
    app, credential_verifier, scope_calls, authorizer_calls = build_app()
    response = post(TestClient(app, base_url="https://testserver"))

    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {"credential", "token_type", "expires_in"}
    assert payload["token_type"] == "Bearer"
    assert payload["expires_in"] == 120
    assert credential_verifier.verify(
        payload["credential"], expected_attempt_id=ATTEMPT
    ) == WORKER
    assert scope_calls == [(ATTEMPT, "v3")]
    assert authorizer_calls[0] == (TENANT, PRINCIPAL)
    assert authorizer_calls[-1][1] == ATTEMPT


def test_exchange_does_not_accept_tenant_or_worker_selectors_from_body():
    app, _, scope_calls, authorizer_calls = build_app()
    response = post(
        TestClient(app, base_url="https://testserver"),
        body={
            "attempt_id": ATTEMPT,
            "tenant_id": str(uuid4()),
            "principal_id": str(uuid4()),
            "worker_id": "attacker-worker",
            "pipeline_id": str(uuid4()),
        },
    )

    assert response.status_code == 400
    assert scope_calls == []
    assert authorizer_calls == []


def test_exchange_rejects_duplicate_attempt_fields_before_scope_resolution():
    app, _, scope_calls, _ = build_app()
    client = TestClient(app, base_url="https://testserver")
    response = client.post(
        "/internal/validation/circleci/credential",
        content='{"attempt_id":"' + ATTEMPT + '","attempt_id":"' + str(uuid4()) + '"}',
        headers={
            "Authorization": "Bearer signed-circleci-oidc-token",
            "Content-Type": "application/json",
        },
    )
    assert response.status_code == 400
    assert scope_calls == []


@pytest.mark.parametrize("token", ["", "not-a-token", "signed-circleci-oidc-token extra"])
def test_exchange_rejects_missing_or_malformed_oidc_bearer(token):
    app, _, scope_calls, _ = build_app()
    response = post(TestClient(app, base_url="https://testserver"), token=token)
    assert response.status_code == 401
    assert scope_calls == []


def test_exchange_fails_closed_when_authenticated_scope_is_malformed():
    async def resolver(_request):
        return {"tenant_id": str(uuid4()), "principal_id": str(uuid4()), "worker_id": WORKER}

    app, _, _, authorizer_calls = build_app(resolver=resolver)
    response = post(TestClient(app, base_url="https://testserver"))
    assert response.status_code == 503
    assert response.json() == {"detail": "credential_exchange_unavailable"}
    assert authorizer_calls == []



def test_exchange_rejects_attempt_authorizer_denial_without_issuing_a_credential():
    def deny(_tenant_id, _principal_id):
        return lambda _identity, _attempt_id: None

    app, _, scope_calls, _ = build_app(authorizer_factory=deny)
    response = post(TestClient(app, base_url="https://testserver"))

    assert response.status_code == 401
    assert response.json() == {"detail": "circleci_identity_not_authorized"}
    assert scope_calls == [True]



@pytest.mark.parametrize(
    "changes",
    [
        {"token_version": "v2"},
        {"allowed_checkout_ref": None},
        {"allowed_config_source": None},
        {"allowed_config_ref": None},
    ],
)
def test_route_requires_circleci_v3_with_pinned_checkout_and_config(changes):
    verifier = FakeOIDCVerifier()
    for key, value in changes.items():
        setattr(verifier, key, value)

    with pytest.raises(CircleCICredentialRouteConfigurationError):
        create_circleci_credential_exchange_router(
            verifier=verifier,
            resolve_scope=lambda _request: None,
            authorizer_factory=lambda _tenant, _principal: lambda _identity, _attempt: WORKER,
            worker_signing_private_key=Ed25519PrivateKey.generate(),
        )


def test_exchange_requires_https_even_if_caller_disables_flag():
    with pytest.raises(CircleCICredentialRouteConfigurationError, match="requires HTTPS"):
        create_circleci_credential_exchange_router(
            verifier=FakeOIDCVerifier(),
            resolve_scope=lambda _request: None,
            authorizer_factory=lambda _tenant, _principal: lambda _identity, _attempt: WORKER,
            worker_signing_private_key=Ed25519PrivateKey.generate(),
            require_https=False,
        )


def test_exchange_rejects_plain_http_before_resolving_scope():
    app, _, scope_calls, _ = build_app()
    response = post(TestClient(app, base_url="http://testserver"))
    assert response.status_code == 400
    assert response.json() == {"detail": "https_required"}
    assert scope_calls == []
