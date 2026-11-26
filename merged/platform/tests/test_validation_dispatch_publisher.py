"""Contract tests for the fail-closed opaque validation queue publisher."""
from __future__ import annotations

from uuid import uuid4

import pytest

from omnis.validation_dispatch_publisher import (
    MESSAGE_SCHEMA,
    ValidationDispatchPublishError,
    ValidationDispatchPublisher,
    parse_validation_dispatch_message,
)


def prepared_dispatch():
    return {
        "dispatch_id": str(uuid4()),
        "tenant_id": str(uuid4()),
        "job_id": str(uuid4()),
        "attempt_id": str(uuid4()),
        "worker_id": "worker-vm-17",
        "manifest_sha256": "a" * 64,
        "state": "prepared",
        "signed_manifest": {"payload": {"nonce": "must-not-leak"}},
        "patch": "secret patch content",
        "command": "sh -c unsafe",
    }


class FakeLedger:
    def __init__(self, dispatch):
        self.events = []
        self.dispatch = dispatch
        self.fail_mark_published = False
        self.fail_abandon = False

    def begin_publish(self, **kwargs):
        self.events.append(("begin_publish", kwargs))
        return {**self.dispatch, "state": "publishing"}

    def mark_published(self, **kwargs):
        self.events.append(("mark_published", kwargs))
        if self.fail_mark_published:
            raise RuntimeError("database acknowledgement write failed")
        return {"state": "published"}

    def abandon(self, **kwargs):
        self.events.append(("abandon", kwargs))
        if self.fail_abandon:
            raise RuntimeError("database unavailable during abandonment")
        return {"state": "abandoned"}


class FakeQueue:
    def __init__(self, message_id="broker-ack-17", error=None):
        self.message_id = message_id
        self.error = error
        self.calls = []

    def publish(self, message, *, idempotency_key):
        self.calls.append((dict(message), idempotency_key))
        if self.error:
            raise self.error
        return self.message_id


def test_publisher_sends_only_opaque_dispatch_metadata_and_persists_ack():
    dispatch = prepared_dispatch()
    ledger, queue = FakeLedger(dispatch), FakeQueue()
    publisher = ValidationDispatchPublisher(ledger=ledger, queue=queue)

    result = publisher.publish_prepared(
        tenant_id=dispatch["tenant_id"],
        principal_id=str(uuid4()),
        dispatch=dispatch,
    )

    assert [event[0] for event in ledger.events] == ["begin_publish", "mark_published"]
    message, idempotency_key = queue.calls[0]
    assert idempotency_key == dispatch["attempt_id"]
    assert message == {
        "schema": MESSAGE_SCHEMA,
        "tenant_id": dispatch["tenant_id"],
        "job_id": dispatch["job_id"],
        "attempt_id": dispatch["attempt_id"],
        "worker_id": dispatch["worker_id"],
        "manifest_sha256": dispatch["manifest_sha256"],
    }
    assert "patch" not in message
    assert "signed_manifest" not in message
    assert "command" not in message
    assert result["state"] == "published"
    assert result["broker_message_id"] == "broker-ack-17"


def test_broker_exception_abandons_attempt_and_never_retries():
    dispatch = prepared_dispatch()
    ledger = FakeLedger(dispatch)
    queue = FakeQueue(error=TimeoutError("broker timed out after request"))
    publisher = ValidationDispatchPublisher(ledger=ledger, queue=queue)

    with pytest.raises(ValidationDispatchPublishError, match="must not be retried") as caught:
        publisher.publish_prepared(
            tenant_id=dispatch["tenant_id"],
            principal_id=str(uuid4()),
            dispatch=dispatch,
        )

    assert caught.value.attempt_id == dispatch["attempt_id"]
    assert caught.value.outcome_uncertain is True
    assert [event[0] for event in ledger.events] == ["begin_publish", "abandon"]
    assert len(queue.calls) == 1


def test_invalid_broker_ack_is_treated_as_uncertain_and_abandoned():
    dispatch = prepared_dispatch()
    ledger = FakeLedger(dispatch)
    queue = FakeQueue(message_id=" " * 3)
    publisher = ValidationDispatchPublisher(ledger=ledger, queue=queue)

    with pytest.raises(ValidationDispatchPublishError, match="must not be retried"):
        publisher.publish_prepared(
            tenant_id=dispatch["tenant_id"],
            principal_id=str(uuid4()),
            dispatch=dispatch,
        )

    assert [event[0] for event in ledger.events] == ["begin_publish", "abandon"]
    assert len(queue.calls) == 1


def test_failed_ack_persistence_never_causes_a_second_publish():
    dispatch = prepared_dispatch()
    ledger, queue = FakeLedger(dispatch), FakeQueue()
    ledger.fail_mark_published = True
    publisher = ValidationDispatchPublisher(ledger=ledger, queue=queue)

    with pytest.raises(ValidationDispatchPublishError, match="do not republish"):
        publisher.publish_prepared(
            tenant_id=dispatch["tenant_id"],
            principal_id=str(uuid4()),
            dispatch=dispatch,
        )

    assert [event[0] for event in ledger.events] == [
        "begin_publish", "mark_published", "abandon"
    ]
    assert len(queue.calls) == 1


def test_abandonment_failure_reports_operator_reconciliation_required():
    dispatch = prepared_dispatch()
    ledger = FakeLedger(dispatch)
    queue = FakeQueue(error=TimeoutError("unknown broker outcome"))
    ledger.fail_abandon = True
    publisher = ValidationDispatchPublisher(ledger=ledger, queue=queue)

    with pytest.raises(ValidationDispatchPublishError, match="operator reconciliation") as caught:
        publisher.publish_prepared(
            tenant_id=dispatch["tenant_id"],
            principal_id=str(uuid4()),
            dispatch=dispatch,
        )

    assert caught.value.outcome_uncertain is True
    assert [event[0] for event in ledger.events] == ["begin_publish", "abandon"]
    assert len(queue.calls) == 1


@pytest.mark.parametrize("mutation", [
    {"state": "published"},
    {"manifest_sha256": "A" * 64},
    {"worker_id": "../worker"},
])
def test_publisher_rejects_invalid_prepared_metadata_before_side_effect(mutation):
    dispatch = {**prepared_dispatch(), **mutation}
    ledger, queue = FakeLedger(dispatch), FakeQueue()
    publisher = ValidationDispatchPublisher(ledger=ledger, queue=queue)

    with pytest.raises(ValueError):
        publisher.publish_prepared(
            tenant_id=dispatch["tenant_id"],
            principal_id=str(uuid4()),
            dispatch=dispatch,
        )

    assert ledger.events == []
    assert queue.calls == []


def test_publisher_rejects_tenant_scope_mismatch_before_side_effect():
    dispatch = prepared_dispatch()
    ledger, queue = FakeLedger(dispatch), FakeQueue()
    publisher = ValidationDispatchPublisher(ledger=ledger, queue=queue)

    with pytest.raises(ValueError, match="tenant"):
        publisher.publish_prepared(
            tenant_id=str(uuid4()),
            principal_id=str(uuid4()),
            dispatch=dispatch,
        )

    assert ledger.events == []
    assert queue.calls == []


@pytest.mark.parametrize("field,value", [
    ("tenant_id", str(uuid4())),
    ("job_id", str(uuid4())),
    ("attempt_id", str(uuid4())),
    ("worker_id", "different-worker"),
    ("manifest_sha256", "b" * 64),
])
def test_publisher_rejects_caller_metadata_that_differs_from_persisted_row(field, value):
    dispatch = prepared_dispatch()
    persisted = {**dispatch, field: value}
    ledger, queue = FakeLedger(persisted), FakeQueue()
    publisher = ValidationDispatchPublisher(ledger=ledger, queue=queue)

    with pytest.raises(ValidationDispatchPublishError, match="persisted dispatch metadata"):
        publisher.publish_prepared(
            tenant_id=dispatch["tenant_id"],
            principal_id=str(uuid4()),
            dispatch=dispatch,
        )

    assert [event[0] for event in ledger.events] == ["begin_publish", "abandon"]
    assert queue.calls == []



def test_dispatch_message_parser_accepts_only_exact_opaque_schema():
    dispatch = prepared_dispatch()
    message = {
        "schema": MESSAGE_SCHEMA,
        "tenant_id": dispatch["tenant_id"],
        "job_id": dispatch["job_id"],
        "attempt_id": dispatch["attempt_id"],
        "worker_id": dispatch["worker_id"],
        "manifest_sha256": dispatch["manifest_sha256"],
    }
    parsed = parse_validation_dispatch_message(message)
    assert parsed.to_dict() == message
    with pytest.raises((AttributeError, TypeError)):
        parsed.worker_id = "attacker-worker"


@pytest.mark.parametrize("mutation", [
    {"patch": "do not accept source code"},
    {"signed_manifest": {"payload": {"nonce": "secret"}}},
    {"command": "do not accept executable commands"},
    {"credential": "do not accept secrets"},
])
def test_dispatch_message_parser_rejects_untrusted_extra_fields(mutation):
    dispatch = prepared_dispatch()
    message = {
        "schema": MESSAGE_SCHEMA,
        "tenant_id": dispatch["tenant_id"],
        "job_id": dispatch["job_id"],
        "attempt_id": dispatch["attempt_id"],
        "worker_id": dispatch["worker_id"],
        "manifest_sha256": dispatch["manifest_sha256"],
        **mutation,
    }
    with pytest.raises(ValueError, match="unsupported fields"):
        parse_validation_dispatch_message(message)


def test_dispatch_message_parser_rejects_missing_and_wrong_schema():
    dispatch = prepared_dispatch()
    message = {
        "schema": "omnis-validation-dispatch-v0",
        "tenant_id": dispatch["tenant_id"],
        "job_id": dispatch["job_id"],
        "attempt_id": dispatch["attempt_id"],
        "worker_id": dispatch["worker_id"],
        "manifest_sha256": dispatch["manifest_sha256"],
    }
    with pytest.raises(ValueError, match="schema"):
        parse_validation_dispatch_message(message)
    del message["worker_id"]
    message["schema"] = MESSAGE_SCHEMA
    with pytest.raises(ValueError, match="missing or unsupported"):
        parse_validation_dispatch_message(message)
