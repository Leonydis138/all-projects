from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from omnis.validation_protocol import MANIFEST_SCHEMA, canonical_json, sha256_hex
from omnis.validation_scheduler import (
    ValidationDispatchScheduler,
    ValidationSchedulerError,
)


TENANT = str(uuid4())
PRINCIPAL = str(uuid4())
JOB = str(uuid4())
ATTEMPT = str(uuid4())
WORKER = "worker-cape-01"
PROFILE = {
    "profile_version": "1",
    "image_digest": "sha256:" + "a" * 64,
    "command_sha256": "b" * 64,
}


class FakeNonceRegistry:
    def __init__(self):
        self.registered = []
        self.consumed = []

    def register(self, **kwargs):
        self.registered.append(kwargs)

    def consume(self, **kwargs):
        self.consumed.append(kwargs)
        return True


class FakeLedger:
    def __init__(self):
        self.prepared = []

    def prepare(self, **kwargs):
        self.prepared.append(kwargs)
        payload = kwargs["signed_manifest"]["payload"]
        return {
            "tenant_id": kwargs["tenant_id"],
            "job_id": kwargs["job_id"],
            "attempt_id": payload["attempt_id"],
            "worker_id": kwargs["worker_id"],
            "manifest_sha256": sha256_hex(canonical_json(kwargs["signed_manifest"])),
            "state": "prepared",
        }


class FakePublisher:
    def __init__(self):
        self.calls = []

    def publish_prepared(self, **kwargs):
        self.calls.append(kwargs)
        return {"state": "published", "attempt_id": kwargs["dispatch"]["attempt_id"]}


def manifest_payload(**overrides):
    now = datetime.now(timezone.utc)
    payload = {
        "schema": MANIFEST_SCHEMA,
        "attempt_id": ATTEMPT,
        "tenant_id": TENANT,
        "job_id": JOB,
        "proposal_sha256": "1" * 64,
        "patch_sha256": "2" * 64,
        "repository": "Leonydis138/all-projects",
        "base_commit_sha": "3" * 40,
        "source_tree_sha256": "4" * 64,
        "profile_id": "python-ci",
        "profile_version": PROFILE["profile_version"],
        "image_digest": PROFILE["image_digest"],
        "command_sha256": PROFILE["command_sha256"],
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=5)).isoformat(),
        "audience": WORKER,
        "nonce": "N" * 40,
    }
    payload.update(overrides)
    return payload


def build_scheduler():
    nonce = FakeNonceRegistry()
    ledger = FakeLedger()
    publisher = FakePublisher()
    scheduler = ValidationDispatchScheduler(
        nonce_registry=nonce,
        dispatch_ledger=ledger,
        publisher=publisher,
        scheduler_private_key=Ed25519PrivateKey.generate(),
        allowed_profiles={"python-ci": PROFILE},
    )
    return scheduler, nonce, ledger, publisher


def test_dispatch_registers_consumes_persists_then_publishes():
    scheduler, nonce, ledger, publisher = build_scheduler()

    result = scheduler.dispatch(
        tenant_id=TENANT,
        principal_id=PRINCIPAL,
        manifest_payload=manifest_payload(),
    )

    assert result == {"state": "published", "attempt_id": ATTEMPT}
    assert len(nonce.registered) == 1
    assert len(nonce.consumed) == 1
    assert len(ledger.prepared) == 1
    assert len(publisher.calls) == 1
    assert nonce.registered[0]["attempt_id"] == ATTEMPT
    assert ledger.prepared[0]["signed_manifest"]["payload"]["audience"] == WORKER


def test_dispatch_rejects_tenant_scope_mismatch_before_nonce_write():
    scheduler, nonce, ledger, publisher = build_scheduler()

    with pytest.raises(ValidationSchedulerError, match="tenant"):
        scheduler.dispatch(
            tenant_id=str(uuid4()),
            principal_id=PRINCIPAL,
            manifest_payload=manifest_payload(),
        )

    assert nonce.registered == []
    assert ledger.prepared == []
    assert publisher.calls == []


def test_dispatch_rejects_unapproved_profile_before_nonce_write():
    scheduler, nonce, ledger, publisher = build_scheduler()

    with pytest.raises(ValidationSchedulerError, match="profile"):
        scheduler.dispatch(
            tenant_id=TENANT,
            principal_id=PRINCIPAL,
            manifest_payload=manifest_payload(image_digest="sha256:" + "f" * 64),
        )

    assert nonce.registered == []
    assert ledger.prepared == []
    assert publisher.calls == []


def test_dispatch_does_not_publish_when_nonce_consumption_fails():
    scheduler, nonce, ledger, publisher = build_scheduler()
    nonce.consume = lambda **_kwargs: False

    with pytest.raises(ValidationSchedulerError, match="do not reuse"):
        scheduler.dispatch(
            tenant_id=TENANT,
            principal_id=PRINCIPAL,
            manifest_payload=manifest_payload(),
        )

    assert ledger.prepared == []
    assert publisher.calls == []


def test_dispatch_failure_after_nonce_consumption_requires_new_attempt():
    scheduler, nonce, ledger, publisher = build_scheduler()
    ledger.prepare = lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("db down"))

    with pytest.raises(ValidationSchedulerError, match="new attempt"):
        scheduler.dispatch(
            tenant_id=TENANT,
            principal_id=PRINCIPAL,
            manifest_payload=manifest_payload(),
        )

    assert len(nonce.consumed) == 1
    assert publisher.calls == []
