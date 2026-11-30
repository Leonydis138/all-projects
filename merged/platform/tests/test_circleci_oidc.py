from __future__ import annotations

import base64
import json
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives import hashes
import pytest

from omnis.circleci_oidc import (
    CircleCIAttemptCredentialExchange,
    CircleCIOIDCError,
    CircleCIOIDCVerifier,
)

ORG = "11111111-1111-4111-8111-111111111111"
PROJECT = "22222222-2222-4222-8222-222222222222"
WORKFLOW = "33333333-3333-4333-8333-333333333333"
JOB = "44444444-4444-4444-8444-444444444444"
ATTEMPT = "55555555-5555-4555-8555-55555555555a"
NOW = 1_800_000_000


def enc(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def token_fixture(*, changes=None):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = key.public_key().public_numbers()
    jwk = {"kty": "RSA", "use": "sig", "alg": "RS256", "kid": "circleci-test-key",
           "n": enc(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")),
           "e": enc(numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big"))}
    claims = {
        "iss": f"https://oidc.circleci.com/org/{ORG}", "sub": f"org/{ORG}/project/{PROJECT}",
        "aud": PROJECT, "iat": NOW - 5, "nbf": NOW - 5, "exp": NOW + 300,
        "oidc.circleci.com/project-id": PROJECT,
        "oidc.circleci.com/workflow-id": WORKFLOW,
        "oidc.circleci.com/job-id": JOB,
        "oidc.circleci.com/vcs-origin": "https://github.com/Leonydis138/all-projects",
        "oidc.circleci.com/vcs-ref": "refs/heads/feature/worker",
    }
    claims.update(changes or {})
    header = enc(json.dumps({"alg": "RS256", "kid": jwk["kid"], "typ": "JWT"}, separators=(",", ":")).encode())
    payload = enc(json.dumps(claims, separators=(",", ":")).encode())
    signing_input = f"{header}.{payload}".encode()
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{enc(signature)}", {"keys": [jwk]}


def verifier(jwks):
    return CircleCIOIDCVerifier(
        organization_id=ORG, project_id=PROJECT,
        allowed_vcs_origin="https://github.com/Leonydis138/all-projects",
        allowed_vcs_ref_prefix="refs/heads/", jwks_provider=lambda: jwks,
        clock=lambda: NOW,
    )


def test_valid_circleci_identity_exchanges_only_for_authorized_attempt():
    token, jwks = token_fixture()
    calls = []
    exchange = CircleCIAttemptCredentialExchange(
        verifier=verifier(jwks),
        authorize_attempt=lambda identity, attempt: calls.append((identity.job_id, attempt)) or "worker-circleci",
        issue_credential=lambda worker, attempt: f"issued:{worker}:{attempt}",
    )
    assert exchange.exchange(oidc_token=token, attempt_id=ATTEMPT) == f"issued:worker-circleci:{ATTEMPT}"
    assert calls == [(JOB, ATTEMPT)]


@pytest.mark.parametrize("changes,match", [
    ({"iss": "https://evil.example"}, "issuer"),
    ({"aud": "wrong-project"}, "audience"),
    ({"oidc.circleci.com/project-id": "99999999-9999-4999-8999-999999999999"}, "project"),
    ({"oidc.circleci.com/vcs-origin": "https://evil.example/repo"}, "origin"),
    ({"oidc.circleci.com/vcs-ref": "refs/tags/v1"}, "ref"),
    ({"exp": NOW - 100}, "expired"),
    ({"oidc.circleci.com/job-id": "not-a-uuid"}, "canonical UUID"),
])
def test_invalid_signed_claims_are_rejected(changes, match):
    token, jwks = token_fixture(changes=changes)
    with pytest.raises(CircleCIOIDCError, match=match):
        verifier(jwks).verify(token)


def test_signature_tampering_and_unknown_kid_are_rejected():
    token, jwks = token_fixture()
    header, payload, signature = token.split(".")
    altered = f"{header}.{payload}.{enc(b'bad-signature')}"
    with pytest.raises(CircleCIOIDCError, match="signature"):
        verifier(jwks).verify(altered)
    jwks["keys"][0]["kid"] = "untrusted"
    with pytest.raises(CircleCIOIDCError, match="not present"):
        verifier(jwks).verify(token)


def test_exchange_rejects_attempt_not_authorized_and_noncanonical_uuid():
    token, jwks = token_fixture()
    exchange = CircleCIAttemptCredentialExchange(
        verifier=verifier(jwks), authorize_attempt=lambda identity, attempt: None,
        issue_credential=lambda worker, attempt: "never",
    )
    with pytest.raises(CircleCIOIDCError, match="not authorized"):
        exchange.exchange(oidc_token=token, attempt_id=ATTEMPT)
    with pytest.raises(CircleCIOIDCError, match="canonical UUID"):
        exchange.exchange(oidc_token=token, attempt_id=ATTEMPT.upper())
