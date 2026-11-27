"""Tests for scheduler manifest issuance and durable nonce ordering."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from omnis.signed_validation_scheduler import ValidationDispatchIssuer
from omnis.validation_protocol import key_id_for_public_key, public_key_bytes, verify_manifest


class FakeNonceRegistry:
    def __init__(self):
        self.events = []
        self.registered = None

    def register(self, **kwargs):
        self.events.append("register")
        self.registered = kwargs

    def consumer(self, *, tenant_id, principal_id, attempt_id, audience):
        def consume(nonce, expires_at):
            self.events.append("consume")
            assert self.registered["tenant_id"] == tenant_id
            assert self.registered["principal_id"] == principal_id
            assert self.registered["attempt_id"] == attempt_id
            assert self.registered["audience"] == audience
            assert self.registered["nonce"] == nonce
            assert self.registered["expires_at"] == expires_at
            return True
        return consume


def test_scheduler_registers_and_consumes_nonce_before_returning_manifest():
    scheduler_key = Ed25519PrivateKey.generate()
    worker_key = Ed25519PrivateKey.generate()
    worker_public = public_key_bytes(worker_key)
    worker_key_id = key_id_for_public_key(worker_public)
    worker_id = "worker-vm-09"
    profile = {
        "profile_version": "1.0.0",
        "image_digest": "sha256:" + "a" * 64,
        "command_sha256": hashlib.sha256(b"fixed-command").hexdigest(),
    }
    registry = FakeNonceRegistry()
    issuer = ValidationDispatchIssuer(
        scheduler_private_key=scheduler_key,
        nonce_registry=registry,
        allowed_profiles={"python-ci": profile},
        allowed_repositories={"owner/repo"},
        trusted_worker_ids={worker_key_id: worker_id},
        nonce_principal_id="00000000-0000-4000-8000-000000000001",
    )
    manifest = issuer.issue(
        tenant_id="00000000-0000-4000-8000-000000000002",
        job_id="00000000-0000-4000-8000-000000000003",
        worker_id=worker_id,
        repository="owner/repo",
        base_commit_sha="b" * 40,
        proposal_sha256="c" * 64,
        patch_sha256="d" * 64,
        source_tree_sha256="e" * 64,
        profile_id="python-ci",
    )
    scheduler_public = public_key_bytes(scheduler_key)
    verified = verify_manifest(
        manifest,
        {key_id_for_public_key(scheduler_public): scheduler_public},
        expected_audience=worker_id,
        allowed_profiles={"python-ci": profile},
        consume_nonce=lambda *_: True,
    )
    assert registry.events == ["register", "consume"]
    assert verified["attempt_id"] == registry.registered["attempt_id"]
    assert manifest["payload"]["audience"] == worker_id


def test_scheduler_refuses_unallowlisted_repository_or_worker():
    scheduler_key = Ed25519PrivateKey.generate()
    registry = FakeNonceRegistry()
    issuer = ValidationDispatchIssuer(
        scheduler_private_key=scheduler_key,
        nonce_registry=registry,
        allowed_profiles={"python-ci": {
            "profile_version": "1.0.0",
            "image_digest": "sha256:" + "a" * 64,
            "command_sha256": "b" * 64,
        }},
        allowed_repositories={"owner/repo"},
        trusted_worker_ids={"f" * 64: "worker-vm-09"},
        nonce_principal_id="00000000-0000-4000-8000-000000000001",
    )
    import pytest
    with pytest.raises(ValueError, match="repository"):
        issuer.issue(
            tenant_id="00000000-0000-4000-8000-000000000002",
            job_id="00000000-0000-4000-8000-000000000003",
            worker_id="worker-vm-09",
            repository="attacker/repo",
            base_commit_sha="b" * 40,
            proposal_sha256="c" * 64,
            patch_sha256="d" * 64,
            source_tree_sha256="e" * 64,
            profile_id="python-ci",
        )
    assert registry.events == []


def test_scheduler_accepts_only_canonical_preallocated_attempt_id():
    import pytest
    from uuid import uuid4

    scheduler_key = Ed25519PrivateKey.generate()
    worker_key = Ed25519PrivateKey.generate()
    worker_id = "worker-vm-09"
    worker_key_id = key_id_for_public_key(public_key_bytes(worker_key))
    profile = {
        "profile_version": "1.0.0",
        "image_digest": "sha256:" + "a" * 64,
        "command_sha256": hashlib.sha256(b"fixed-command").hexdigest(),
    }
    registry = FakeNonceRegistry()
    issuer = ValidationDispatchIssuer(
        scheduler_private_key=scheduler_key,
        nonce_registry=registry,
        allowed_profiles={"python-ci": profile},
        allowed_repositories={"owner/repo"},
        trusted_worker_ids={worker_key_id: worker_id},
        nonce_principal_id="00000000-0000-4000-8000-000000000001",
    )
    attempt_id = str(uuid4())
    manifest = issuer.issue(
        tenant_id="00000000-0000-4000-8000-000000000002",
        job_id="00000000-0000-4000-8000-000000000003",
        worker_id=worker_id,
        repository="owner/repo",
        base_commit_sha="b" * 40,
        proposal_sha256="c" * 64,
        patch_sha256="d" * 64,
        source_tree_sha256="e" * 64,
        profile_id="python-ci",
        attempt_id=attempt_id,
    )
    assert manifest["payload"]["attempt_id"] == attempt_id
    assert registry.registered["attempt_id"] == attempt_id
    with pytest.raises(ValueError, match="canonical UUID"):
        issuer.issue(
            tenant_id="00000000-0000-4000-8000-000000000002",
            job_id="00000000-0000-4000-8000-000000000003",
            worker_id=worker_id,
            repository="owner/repo",
            base_commit_sha="b" * 40,
            proposal_sha256="c" * 64,
            patch_sha256="d" * 64,
            source_tree_sha256="e" * 64,
            profile_id="python-ci",
            attempt_id="NOT-A-UUID",
        )
