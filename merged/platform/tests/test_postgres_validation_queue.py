"""Tests for the PostgreSQL-backed at-least-once validation queue."""
from __future__ import annotations

import re
from uuid import UUID, uuid4

import pytest

from omnis.postgres_validation_queue import PostgresValidationQueue, ValidationQueueError
from omnis.validation_dispatch_publisher import MESSAGE_SCHEMA


TENANT = str(uuid4())
PRINCIPAL = str(uuid4())
ATTEMPT = str(uuid4())
JOB = str(uuid4())
QUEUE_ID = str(uuid4())
LEASE = str(uuid4())


def message(**overrides):
    return {
        "schema": MESSAGE_SCHEMA,
        "tenant_id": TENANT,
        "job_id": JOB,
        "attempt_id": ATTEMPT,
        "worker_id": "worker-17",
        "manifest_sha256": "a" * 64,
        **overrides,
    }


class FakeCursor:
    def __init__(self, responses):
        self.responses = list(responses)
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, query, params=None):
        self.statements.append((query, params))

    def fetchone(self):
        return self.responses.pop(0) if self.responses else None

    def fetchall(self):
        return self.responses.pop(0) if self.responses else []


class FakeDB:
    def __init__(self, responses):
        self.cur = FakeCursor(responses)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def cursor(self):
        return self.cur


class DBFactory:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.connections = []

    def __call__(self):
        db = FakeDB(self.responses.pop(0) if self.responses else [])
        self.connections.append(db)
        return db


def _business_statements(factory):
    # _scope() issues set_config() session bindings before each business statement.
    return [s for s in factory.connections[0].cur.statements if "set_config" not in s[0]]


def queue(factory):
    return PostgresValidationQueue(
        "postgresql://queue.invalid/omnis",
        tenant_id=TENANT,
        principal_id=PRINCIPAL,
        connect_factory=factory,
    )


def test_publish_inserts_only_allowlisted_opaque_envelope():
    factory = DBFactory([{"queue_id": QUEUE_ID}])
    result = queue(factory).publish(message(), idempotency_key=ATTEMPT)
    assert result == QUEUE_ID
    statements = factory.connections[0].cur.statements
    insert = next(sql for sql, _ in statements if "INSERT INTO omnis.tenant_validation_dispatch_queue" in sql)
    assert "ON CONFLICT (tenant_id, attempt_id) DO NOTHING" in insert
    assert "signed_manifest" not in insert
    assert not re.search(r"\bpatch\b", insert)
    assert "command" not in insert


def test_publish_is_idempotent_for_identical_unacknowledged_attempt():
    factory = DBFactory(
        [None, {"queue_id": QUEUE_ID, "message_json": message(), "acked_at": None}]
    )
    assert queue(factory).publish(message(), idempotency_key=ATTEMPT) == QUEUE_ID
    assert len(factory.connections[0].cur.statements) == 4


def test_publish_rejects_attempt_reuse_with_different_payload():
    altered = message(worker_id="worker-other")
    factory = DBFactory([None, {"queue_id": QUEUE_ID, "message_json": altered, "acked_at": None}])
    with pytest.raises(ValidationQueueError, match="already bound"):
        queue(factory).publish(message(), idempotency_key=ATTEMPT)


def test_publish_rejects_cross_tenant_and_non_attempt_idempotency_before_database():
    factory = DBFactory()
    with pytest.raises(ValidationQueueError, match="tenant"):
        queue(factory).publish(message(tenant_id=str(uuid4())), idempotency_key=ATTEMPT)
    with pytest.raises(ValidationQueueError, match="idempotency key"):
        queue(factory).publish(message(), idempotency_key=str(uuid4()))
    assert factory.connections == []


def test_receive_leases_only_published_dispatches_with_skip_locked():
    row = {
        "queue_id": QUEUE_ID,
        "message_json": message(),
        "lease_token": LEASE,
        "lease_expires_at": None,
        "delivery_count": 1,
    }
    factory = DBFactory([[row]])
    deliveries = queue(factory).receive(worker_id="worker-17", consumer_id="consumer-1")
    assert deliveries[0]["queue_id"] == QUEUE_ID
    assert deliveries[0]["lease_token"] == LEASE
    sql = factory.connections[0].cur.statements[-1][0]
    assert "FOR UPDATE OF q SKIP LOCKED" in sql
    assert "d.state='published'" in sql
    assert "d.manifest_sha256=q.manifest_sha256" in sql
    assert "d.job_id=q.job_id" in sql


def test_receive_rejects_invalid_limits_without_database_access():
    factory = DBFactory()
    with pytest.raises(ValidationQueueError, match="limit"):
        queue(factory).receive(worker_id="worker-17", consumer_id="consumer-1", limit=51)
    with pytest.raises(ValidationQueueError, match="lease_seconds"):
        queue(factory).receive(worker_id="worker-17", consumer_id="consumer-1", lease_seconds=301)
    assert factory.connections == []


def test_acknowledgement_requires_current_consumer_and_lease_token():
    factory = DBFactory([{"queue_id": QUEUE_ID}])
    queue(factory).acknowledge(queue_id=QUEUE_ID, lease_token=LEASE, consumer_id="consumer-1")
    sql, params = factory.connections[0].cur.statements[-1]
    assert "lease_owner=%s" in sql and "lease_token=%s" in sql and "acked_at IS NULL" in sql
    assert "d.state IN ('passed','failed','blocked','cancelled','timed_out'," in sql
    assert params == (TENANT, QUEUE_ID, "consumer-1", LEASE)


def test_stale_lease_cannot_be_acknowledged():
    factory = DBFactory([None])
    with pytest.raises(ValidationQueueError, match="stale"):
        queue(factory).acknowledge(queue_id=QUEUE_ID, lease_token=LEASE, consumer_id="consumer-1")


def test_release_requires_current_lease_and_uses_bounded_delay():
    factory = DBFactory([{"queue_id": QUEUE_ID}])
    queue(factory).release(
        queue_id=QUEUE_ID, lease_token=LEASE, consumer_id="consumer-1", delay_seconds=15
    )
    sql, params = factory.connections[0].cur.statements[-1]
    assert "available_at=now()" in sql
    assert "lease_token=%s" in sql
    assert "d.state='published'" in sql
    assert params == (15, TENANT, QUEUE_ID, "consumer-1", LEASE)
    with pytest.raises(ValidationQueueError, match="delay_seconds"):
        queue(factory).release(
            queue_id=QUEUE_ID, lease_token=LEASE, consumer_id="consumer-1", delay_seconds=301
        )


def test_reaper_terminalizes_expired_running_attempt_and_acks_atomically():
    candidate = {"queue_id": QUEUE_ID, "attempt_id": ATTEMPT, "state": "running"}
    returned = {"queue_id": QUEUE_ID, "attempt_id": ATTEMPT}
    factory = DBFactory([ [candidate], [returned] ])
    result = queue(factory).reap_expired_leases(limit=10)
    assert result == [{"queue_id": QUEUE_ID, "attempt_id": ATTEMPT}]
    statements = _business_statements(factory)
    select_sql, select_params = statements[0]
    terminalize_sql, terminalize_params = statements[1]
    acknowledge_sql, acknowledge_params = statements[2]
    assert "FOR UPDATE OF q, d SKIP LOCKED" in select_sql
    assert "d.state='running'" in select_sql
    assert "state='infrastructure_error'" in terminalize_sql
    assert "failure_code='worker_lease_expired'" in terminalize_sql
    assert "acked_at=now()" in acknowledge_sql
    assert "d.state IN" in acknowledge_sql
    assert select_params == (TENANT, 10)
    assert terminalize_params == (TENANT, [UUID(ATTEMPT)])
    assert acknowledge_params == (TENANT, [UUID(QUEUE_ID)])


def test_reaper_acknowledges_already_terminal_dispatch_without_rewriting_result():
    candidate = {"queue_id": QUEUE_ID, "attempt_id": ATTEMPT, "state": "passed"}
    returned = {"queue_id": QUEUE_ID, "attempt_id": ATTEMPT}
    factory = DBFactory([[candidate], [returned]])
    assert queue(factory).reap_expired_leases(limit=10) == [
        {"queue_id": QUEUE_ID, "attempt_id": ATTEMPT}
    ]
    statements = _business_statements(factory)
    assert len(statements) == 2
    assert "UPDATE omnis.tenant_validation_dispatch_queue" in statements[1][0]
    # The queue row is acked; the dispatch row is only read (FROM), never rewritten.
    assert "UPDATE omnis.tenant_validation_dispatch " not in statements[1][0]


def test_reaper_only_acknowledges_expired_leases_and_has_bounded_batch():
    factory = DBFactory([[]])
    assert queue(factory).reap_expired_leases(limit=500) == []
    sql, params = factory.connections[0].cur.statements[-1]
    assert "q.lease_expires_at <= now()" in sql
    assert "q.acked_at IS NULL" in sql
    assert params == (TENANT, 500)
    with pytest.raises(ValidationQueueError, match="reap limit"):
        queue(factory).reap_expired_leases(limit=501)


def test_renew_extends_only_the_current_unexpired_lease():
    factory = DBFactory([{"lease_expires_at": "2026-11-27T02:00:00+00:00"}])
    expiry = queue(factory).renew(
        queue_id=QUEUE_ID, lease_token=LEASE, consumer_id="consumer-1", lease_seconds=90
    )
    assert expiry == "2026-11-27T02:00:00+00:00"
    sql, params = factory.connections[0].cur.statements[-1]
    assert "SET lease_expires_at=now()" in sql
    assert "lease_owner=%s" in sql and "lease_token=%s" in sql
    assert "lease_expires_at > now()" in sql
    assert "d.state IN ('published','running')" in sql
    assert params == (90, TENANT, QUEUE_ID, "consumer-1", LEASE)


def test_expired_lease_cannot_be_renewed_acknowledged_or_released():
    factory = DBFactory([None, None, None])
    q = queue(factory)
    with pytest.raises(ValidationQueueError, match="expired"):
        q.renew(queue_id=QUEUE_ID, lease_token=LEASE, consumer_id="consumer-1")
    with pytest.raises(ValidationQueueError, match="stale"):
        q.acknowledge(queue_id=QUEUE_ID, lease_token=LEASE, consumer_id="consumer-1")
    with pytest.raises(ValidationQueueError, match="stale"):
        q.release(queue_id=QUEUE_ID, lease_token=LEASE, consumer_id="consumer-1")
    assert "lease_expires_at > now()" in factory.connections[1].cur.statements[-1][0]
    assert "lease_expires_at > now()" in factory.connections[2].cur.statements[-1][0]


def test_renew_rejects_unbounded_lease_without_database_access():
    factory = DBFactory()
    with pytest.raises(ValidationQueueError, match="lease_seconds"):
        queue(factory).renew(
            queue_id=QUEUE_ID, lease_token=LEASE, consumer_id="consumer-1", lease_seconds=301
        )
    assert factory.connections == []
