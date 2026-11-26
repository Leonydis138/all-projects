"""Tests for authenticated, single-use validation dispatch claims."""
from __future__ import annotations

from uuid import uuid4

import pytest

from omnis.validation_dispatch_claim import (
    ValidationDispatchClaimError,
    ValidationDispatchClaimService,
)
from omnis.validation_dispatch_publisher import MESSAGE_SCHEMA


def message():
    return {
        "schema": MESSAGE_SCHEMA,
        "tenant_id": str(uuid4()),
        "job_id": str(uuid4()),
        "attempt_id": str(uuid4()),
        "worker_id": "worker-vm-17",
        "manifest_sha256": "a" * 64,
    }


class FakeLedger:
    def __init__(self):
        self.calls = []
        self.result = {
            "state": "running",
            "signed_manifest": {"payload": {"attempt_id": "bound-attempt"}, "signature": "sig"},
        }
        self.error = None

    def claim_for_worker(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.result


def test_claim_requires_independent_authenticated_worker_identity():
    ledger = FakeLedger()
    service = ValidationDispatchClaimService(ledger=ledger, control_plane_principal_id=str(uuid4()))
    envelope = message()

    with pytest.raises(ValidationDispatchClaimError, match="does not match"):
        service.claim(queue_message=envelope, authenticated_worker_id="worker-vm-18")

    assert ledger.calls == []


def test_claim_passes_only_allowlisted_identity_to_atomic_ledger():
    ledger = FakeLedger()
    principal = str(uuid4())
    service = ValidationDispatchClaimService(ledger=ledger, control_plane_principal_id=principal)
    envelope = message()

    result = service.claim(queue_message=envelope, authenticated_worker_id="worker-vm-17")

    assert ledger.calls == [{
        "tenant_id": envelope["tenant_id"],
        "principal_id": principal,
        "worker_id": "worker-vm-17",
        "job_id": envelope["job_id"],
        "attempt_id": envelope["attempt_id"],
        "manifest_sha256": envelope["manifest_sha256"],
    }]
    assert result["signed_manifest"] == ledger.result["signed_manifest"]
    assert "signed_manifest" not in envelope


def test_duplicate_or_unavailable_claim_fails_closed():
    ledger = FakeLedger()
    ledger.error = RuntimeError("already running")
    service = ValidationDispatchClaimService(ledger=ledger, control_plane_principal_id=str(uuid4()))

    with pytest.raises(ValidationDispatchClaimError, match="could not be completed"):
        service.claim(queue_message=message(), authenticated_worker_id="worker-vm-17")


def test_claim_rejects_extra_queue_fields_before_database_access():
    ledger = FakeLedger()
    service = ValidationDispatchClaimService(ledger=ledger, control_plane_principal_id=str(uuid4()))
    envelope = {**message(), "signed_manifest": {"secret": "must-not-be-accepted"}}

    with pytest.raises(ValidationDispatchClaimError, match="could not be completed"):
        service.claim(queue_message=envelope, authenticated_worker_id="worker-vm-17")

    assert ledger.calls == []
