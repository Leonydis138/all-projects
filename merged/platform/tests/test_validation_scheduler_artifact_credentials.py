"""Tests for separately scoped scheduler artifact-upload credentials."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
from omnis.validation_scheduler_artifact_credentials import (
    SchedulerArtifactUploadCredentialVerifier,
    SchedulerArtifactCredentialError,
    issue_scheduler_artifact_upload_credential,
)

SCHEDULER = "scheduler-control-01"
WORKER = "worker-vm-17"
ATTEMPT = str(uuid4())


def configured():
    key = Ed25519PrivateKey.generate()
    public = public_key_bytes(key)
    key_id = key_id_for_public_key(public)
    verifier = SchedulerArtifactUploadCredentialVerifier(
        trusted_public_keys={key_id: public},
        trusted_scheduler_ids={key_id: SCHEDULER},
    )
    return key, key_id, verifier


def issue(key, **overrides):
    values = {
        "scheduler_id": SCHEDULER,
        "worker_id": WORKER,
        "attempt_id": ATTEMPT,
        "private_key": key,
    }
    values.update(overrides)
    return issue_scheduler_artifact_upload_credential(**values)


def test_credential_is_bound_to_scheduler_attempt_and_worker():
    key, _, verifier = configured()
    now = datetime.now(timezone.utc)
    token = issue(key, now=now)
    claims = verifier.verify(
        token,
        expected_attempt_id=ATTEMPT,
        expected_worker_id=WORKER,
        now=now + timedelta(seconds=1),
    )
    assert claims.scheduler_id == SCHEDULER
    assert claims.worker_id == WORKER
    assert claims.attempt_id == ATTEMPT
    assert claims.expires_at - claims.issued_at == timedelta(seconds=120)


def test_attempt_and_worker_substitution_are_rejected():
    key, _, verifier = configured()
    token = issue(key)
    with pytest.raises(SchedulerArtifactCredentialError, match="attempt"):
        verifier.verify(token, expected_attempt_id=str(uuid4()), expected_worker_id=WORKER)
    with pytest.raises(SchedulerArtifactCredentialError, match="worker"):
        verifier.verify(token, expected_attempt_id=ATTEMPT, expected_worker_id="worker-vm-18")


def test_signing_key_must_be_provisioned_for_exact_scheduler_identity():
    key, key_id, _ = configured()
    public = public_key_bytes(key)
    verifier = SchedulerArtifactUploadCredentialVerifier(
        trusted_public_keys={key_id: public},
        trusted_scheduler_ids={key_id: "different-scheduler"},
    )
    with pytest.raises(SchedulerArtifactCredentialError, match="not provisioned"):
        verifier.verify(
            issue(key), expected_attempt_id=ATTEMPT, expected_worker_id=WORKER
        )


def test_expired_and_future_credentials_are_rejected():
    key, _, verifier = configured()
    now = datetime.now(timezone.utc)
    expired = issue(key, now=now - timedelta(minutes=10))
    future = issue(key, now=now + timedelta(minutes=2))
    with pytest.raises(SchedulerArtifactCredentialError, match="expired"):
        verifier.verify(expired, expected_attempt_id=ATTEMPT, expected_worker_id=WORKER, now=now)
    with pytest.raises(SchedulerArtifactCredentialError, match="not yet valid"):
        verifier.verify(future, expected_attempt_id=ATTEMPT, expected_worker_id=WORKER, now=now)


def test_credential_lifetime_is_bounded_at_issue_and_verify():
    key, key_id, verifier = configured()
    with pytest.raises(SchedulerArtifactCredentialError, match="between 1 and 300"):
        issue(key, lifetime_seconds=301)
    with pytest.raises(SchedulerArtifactCredentialError, match="between 1 and 300"):
        issue(key, lifetime_seconds=True)


def test_worker_credential_cannot_be_verified_as_scheduler_upload_credential():
    from omnis.validation_worker_credentials import (
        WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
        issue_worker_credential,
    )

    key, _, verifier = configured()
    worker_token = issue_worker_credential(
        worker_id=WORKER,
        attempt_id=ATTEMPT,
        private_key=key,
        audience=WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE,
    )
    with pytest.raises(SchedulerArtifactCredentialError, match="signature or encoding"):
        verifier.verify(
            worker_token, expected_attempt_id=ATTEMPT, expected_worker_id=WORKER
        )


def test_tampered_and_malformed_tokens_are_rejected():
    key, _, verifier = configured()
    token = issue(key)
    altered = ("A" if token[0] != "A" else "B") + token[1:]
    for value in ("", "not-a-token", altered):
        with pytest.raises(SchedulerArtifactCredentialError):
            verifier.verify(value, expected_attempt_id=ATTEMPT, expected_worker_id=WORKER)


def test_credential_requires_canonical_attempt_uuid():
    key, _, _ = configured()
    with pytest.raises(SchedulerArtifactCredentialError, match="canonical UUID"):
        issue(key, attempt_id=ATTEMPT.upper())


def test_verifier_rejects_naive_verification_clock():
    key, _, verifier = configured()
    with pytest.raises(SchedulerArtifactCredentialError, match="timezone-aware"):
        verifier.verify(
            issue(key),
            expected_attempt_id=ATTEMPT,
            expected_worker_id=WORKER,
            now=datetime.now(),
        )
