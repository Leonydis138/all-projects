"""Tests for lease renewal, terminal acknowledgement, and fail-closed retries."""
from __future__ import annotations

import pytest

from omnis.validation_artifacts import ValidationArtifactError
from omnis.validation_queue_consumer import ValidationQueueConsumer, ValidationQueueConsumerError


TENANT = "00000000-0000-4000-8000-000000000001"
PRINCIPAL = "00000000-0000-4000-8000-000000000002"
JOB = "00000000-0000-4000-8000-000000000003"
ATTEMPT = "00000000-0000-4000-8000-000000000004"
QUEUE_ID = "00000000-0000-4000-8000-000000000005"
LEASE = "00000000-0000-4000-8000-000000000006"
WORKER = "worker-vm-17"


def envelope():
    return {
        "schema": "omnis-validation-dispatch-v1",
        "tenant_id": TENANT,
        "job_id": JOB,
        "attempt_id": ATTEMPT,
        "worker_id": WORKER,
        "manifest_sha256": "a" * 64,
    }


class FakeQueue:
    tenant_id = TENANT
    principal_id = PRINCIPAL

    def __init__(self, *, delivery_count=1, reaped=None):
        self.delivery_count = delivery_count
        self.reaped = reaped or []
        self.calls = []
        self.deliveries = [{
            "queue_id": QUEUE_ID,
            "message": envelope(),
            "lease_token": LEASE,
            "lease_expires_at": None,
            "delivery_count": delivery_count,
        }]

    def reap_expired_leases(self, *, limit):
        self.calls.append(("reap", limit))
        result, self.reaped = self.reaped, []
        return result

    def receive(self, *, worker_id, consumer_id, limit, lease_seconds):
        self.calls.append(("receive", worker_id, consumer_id, limit, lease_seconds))
        result, self.deliveries = self.deliveries[:limit], self.deliveries[limit:]
        return result

    def renew(self, **kwargs):
        self.calls.append(("renew", kwargs))
        return None

    def release(self, **kwargs):
        self.calls.append(("release", kwargs))
        return None

    def acknowledge(self, **kwargs):
        self.calls.append(("ack", kwargs))
        return None


class FakeLedger:
    def __init__(self, state="published"):
        self.state = state
        self.calls = []

    def get(self, **kwargs):
        self.calls.append(("get", kwargs))
        return {"state": self.state}

    def reap_stale_prepared(self, **kwargs):
        self.calls.append(("reap_stale_prepared", kwargs))
        return []

    def complete(self, **kwargs):
        self.calls.append(("complete", kwargs))
        self.state = kwargs["status"]
        return {"state": self.state}

    def abandon(self, **kwargs):
        self.calls.append(("abandon", kwargs))
        self.state = "abandoned"
        return {"state": self.state}


class FakeArtifacts:
    def __init__(self, missing=False):
        self.missing = missing
        self.deleted = []
        self.artifact = object()

    def get(self, attempt_id):
        if self.missing:
            raise ValidationArtifactError("artifact does not exist")
        return self.artifact

    def delete(self, attempt_id):
        self.deleted.append(attempt_id)


class FakeTransport:
    worker_id = WORKER

    def __init__(self, ledger, *, final_state="passed", error=None):
        self.ledger = ledger
        self.final_state = final_state
        self.error = error
        self.calls = []

    def execute(self, *, queue_message, artifact):
        self.calls.append((queue_message, artifact))
        if self.error is not None:
            if self.final_state == "running":
                self.ledger.state = "running"
            raise self.error
        self.ledger.state = self.final_state
        return {"attempt_id": queue_message["attempt_id"], "accepted": True}


def consumer(queue, ledger, artifacts, transport, **overrides):
    return ValidationQueueConsumer(
        queue=queue,
        ledger=ledger,
        artifact_store=artifacts,
        transport=transport,
        tenant_id=TENANT,
        principal_id=PRINCIPAL,
        consumer_id="consumer-1",
        **overrides,
    )


def test_success_acknowledges_only_after_terminal_ledger_state_and_deletes_artifact():
    queue = FakeQueue()
    ledger = FakeLedger()
    artifacts = FakeArtifacts()
    transport = FakeTransport(ledger, final_state="passed")
    outcomes = consumer(queue, ledger, artifacts, transport).process_once()
    assert outcomes[0]["state"] == "passed"
    assert outcomes[0]["acknowledged"] is True
    assert ("ack", {
        "queue_id": QUEUE_ID, "lease_token": LEASE, "consumer_id": "consumer-1"
    }) in queue.calls
    assert artifacts.deleted == [ATTEMPT]
    assert transport.calls[0][0] == envelope()


def test_transport_failure_before_claim_releases_for_bounded_retry():
    queue = FakeQueue(delivery_count=1)
    ledger = FakeLedger(state="published")
    artifacts = FakeArtifacts()
    transport = FakeTransport(ledger, error=TimeoutError("worker unavailable"))
    outcomes = consumer(queue, ledger, artifacts, transport).process_once()
    assert outcomes[0]["state"] == "retry_scheduled"
    release = next(call[1] for call in queue.calls if call[0] == "release")
    assert release["delay_seconds"] == 15
    assert artifacts.deleted == []
    assert not any(call[0] == "ack" for call in queue.calls)


def test_delivery_exhaustion_abandons_and_acknowledges_unclaimed_dispatch():
    queue = FakeQueue(delivery_count=3)
    ledger = FakeLedger(state="published")
    artifacts = FakeArtifacts()
    transport = FakeTransport(ledger, error=TimeoutError("worker unavailable"))
    outcomes = consumer(queue, ledger, artifacts, transport, max_deliveries=3).process_once()
    assert outcomes[0]["state"] == "abandoned"
    assert ledger.state == "abandoned"
    assert artifacts.deleted == [ATTEMPT]
    assert any(call[0] == "ack" for call in queue.calls)


def test_failure_after_worker_claim_becomes_terminal_infrastructure_error():
    queue = FakeQueue()
    ledger = FakeLedger(state="published")
    artifacts = FakeArtifacts()
    transport = FakeTransport(ledger, final_state="running", error=TimeoutError("worker lost"))
    outcomes = consumer(queue, ledger, artifacts, transport).process_once()
    assert outcomes[0]["state"] == "infrastructure_error"
    assert ledger.state == "infrastructure_error"
    assert artifacts.deleted == [ATTEMPT]
    assert any(call[0] == "complete" for call in ledger.calls)
    assert any(call[0] == "ack" for call in queue.calls)


def test_worker_receipt_without_collector_terminal_state_is_not_accepted():
    queue = FakeQueue()
    ledger = FakeLedger(state="published")
    artifacts = FakeArtifacts()
    transport = FakeTransport(ledger, final_state="running")
    outcomes = consumer(queue, ledger, artifacts, transport).process_once()
    assert outcomes[0]["state"] == "infrastructure_error"
    assert ledger.state == "infrastructure_error"
    assert artifacts.deleted == [ATTEMPT]


def test_missing_artifact_is_retried_then_abandoned_without_execution():
    queue = FakeQueue(delivery_count=3)
    ledger = FakeLedger(state="published")
    artifacts = FakeArtifacts(missing=True)
    transport = FakeTransport(ledger)
    outcomes = consumer(queue, ledger, artifacts, transport, max_deliveries=3).process_once()
    assert outcomes[0]["state"] == "abandoned"
    assert transport.calls == []
    assert ledger.state == "abandoned"
    assert any(call[0] == "ack" for call in queue.calls)


def test_expired_terminal_delivery_is_reaped_and_artifact_deleted():
    queue = FakeQueue(reaped=[{"attempt_id": ATTEMPT, "state": "passed"}])
    queue.deliveries = []
    ledger = FakeLedger(state="passed")
    artifacts = FakeArtifacts()
    transport = FakeTransport(ledger)
    outcomes = consumer(queue, ledger, artifacts, transport).process_once()
    assert outcomes == []
    assert artifacts.deleted == [ATTEMPT]
    assert not transport.calls


def test_consumer_rejects_wrong_worker_scope():
    queue = FakeQueue()
    queue.deliveries[0]["message"]["worker_id"] = "other-worker"
    ledger = FakeLedger()
    artifacts = FakeArtifacts()
    transport = FakeTransport(ledger)
    with pytest.raises(ValidationQueueConsumerError, match="scope"):
        consumer(queue, ledger, artifacts, transport).process_once()


def test_consumer_rejects_invalid_lease_renewal_configuration():
    queue = FakeQueue()
    ledger = FakeLedger()
    artifacts = FakeArtifacts()
    transport = FakeTransport(ledger)
    with pytest.raises(ValueError, match="renew interval"):
        consumer(queue, ledger, artifacts, transport, lease_seconds=30, renew_interval_seconds=30)


def test_process_once_reaps_stale_unpublished_artifacts_before_polling():
    queue = FakeQueue()
    queue.deliveries = []
    ledger = FakeLedger()
    ledger.reap_stale_prepared = lambda **kwargs: [{"attempt_id": ATTEMPT, "state": "abandoned"}]
    artifacts = FakeArtifacts()
    transport = FakeTransport(ledger)
    consumer(queue, ledger, artifacts, transport).process_once()
    assert artifacts.deleted == [ATTEMPT]
    assert queue.calls[0] == ("reap", 50)
