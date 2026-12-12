from uuid import uuid4

import pytest

from omnis.postgres_validation_dispatch_claim import (
    PostgresValidationDispatchAttemptClaimLedger,
    ValidationDispatchAttemptClaimError,
)


class Cursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class Connection:
    def __init__(self, row):
        self.row = row
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, query, params):
        self.calls.append((query, params))
        return Cursor(self.row)


def row(attempt_id, worker_id):
    return {
        "tenant_id": str(uuid4()),
        "job_id": str(uuid4()),
        "attempt_id": attempt_id,
        "worker_id": worker_id,
        "manifest_sha256": "a" * 64,
        "signed_manifest": {"payload": {"attempt_id": attempt_id}},
        "state": "running",
    }


def test_claim_adapter_uses_only_narrow_attempt_function():
    attempt_id = str(uuid4())
    worker_id = "circleci-worker-01"
    db = Connection(row(attempt_id, worker_id))
    ledger = PostgresValidationDispatchAttemptClaimLedger(
        "postgresql://claim:secret@db.example/omnis",
        connect_factory=lambda: db,
    )
    result = ledger.claim_for_worker_by_attempt(
        attempt_id=attempt_id, worker_id=worker_id
    )
    assert result["attempt_id"] == attempt_id
    assert result["worker_id"] == worker_id
    assert db.calls == [(
        "SELECT * FROM omnis.claim_validation_dispatch_by_attempt(%s, %s)",
        (attempt_id, worker_id),
    )]


@pytest.mark.parametrize("attempt_id", ["not-a-uuid", "A" * 36])
def test_claim_adapter_rejects_noncanonical_attempt_without_database_call(attempt_id):
    db = Connection(None)
    ledger = PostgresValidationDispatchAttemptClaimLedger(
        "postgresql://claim:secret@db.example/omnis",
        connect_factory=lambda: db,
    )
    with pytest.raises(ValidationDispatchAttemptClaimError, match="canonical UUID"):
        ledger.claim_for_worker_by_attempt(attempt_id=attempt_id, worker_id="worker-01")
    assert db.calls == []


def test_claim_adapter_rejects_unavailable_or_already_claimed_attempt():
    db = Connection(None)
    ledger = PostgresValidationDispatchAttemptClaimLedger(
        "postgresql://claim:secret@db.example/omnis",
        connect_factory=lambda: db,
    )
    with pytest.raises(ValidationDispatchAttemptClaimError, match="unavailable"):
        ledger.claim_for_worker_by_attempt(
            attempt_id=str(uuid4()), worker_id="worker-01"
        )
