"""Unit tests for the PostgreSQL scheduler artifact receipt adapter."""
from __future__ import annotations

import pytest

from omnis.postgres_validation_dispatch import (
    PostgresValidationDispatchLedger,
    ValidationDispatchLedgerError,
)

TENANT = "00000000-0000-4000-8000-000000000001"
PRINCIPAL = "00000000-0000-4000-8000-000000000002"
ATTEMPT = "00000000-0000-4000-8000-000000000003"


def valid_receipts():
    return {
        "snapshot.tar": {
            "attempt_id": ATTEMPT, "artifact_name": "snapshot.tar",
            "sha256": "a" * 64, "size_bytes": 1024,
        },
        "patch.diff": {
            "attempt_id": ATTEMPT, "artifact_name": "patch.diff",
            "sha256": "b" * 64, "size_bytes": 128,
        },
    }


class Cursor:
    def __init__(self):
        self.calls = []
        self.row = (True,)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params):
        self.calls.append((query, params))

    def fetchone(self):
        return self.row


class Database:
    def __init__(self):
        self.cur = Cursor()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.cur


def test_receipt_adapter_calls_narrow_database_capability():
    db = Database()
    ledger = PostgresValidationDispatchLedger("postgresql://unused", connect_factory=lambda: db)
    ledger.record_artifact_receipts(
        tenant_id=TENANT, principal_id=PRINCIPAL, attempt_id=ATTEMPT,
        receipts=valid_receipts(),
    )
    assert len(db.cur.calls) == 3  # tenant scope, principal scope, one atomic function call
    query, params = db.cur.calls[-1]
    assert "record_validation_scheduler_artifact_receipts" in query
    assert params[:3] == (TENANT, PRINCIPAL, ATTEMPT)


@pytest.mark.parametrize("mutate", [
    lambda value: value.pop("patch.diff"),
    lambda value: value["patch.diff"].update(sha256="NOT-A-DIGEST"),
    lambda value: value["snapshot.tar"].update(size_bytes=True),
    lambda value: value["snapshot.tar"].update(attempt_id="00000000-0000-4000-8000-000000000099"),
    lambda value: value["snapshot.tar"].update(extra="field"),
])
def test_receipt_adapter_rejects_malformed_receipts_before_database(mutate):
    db = Database()
    receipts = valid_receipts()
    mutate(receipts)
    ledger = PostgresValidationDispatchLedger("postgresql://unused", connect_factory=lambda: db)
    with pytest.raises(ValidationDispatchLedgerError):
        ledger.record_artifact_receipts(
            tenant_id=TENANT, principal_id=PRINCIPAL, attempt_id=ATTEMPT,
            receipts=receipts,
        )
    assert db.cur.calls == []


def test_receipt_adapter_fails_closed_if_database_does_not_confirm_recording():
    db = Database()
    db.cur.row = (False,)
    ledger = PostgresValidationDispatchLedger("postgresql://unused", connect_factory=lambda: db)
    with pytest.raises(ValidationDispatchLedgerError, match="did not confirm"):
        ledger.record_artifact_receipts(
            tenant_id=TENANT, principal_id=PRINCIPAL, attempt_id=ATTEMPT,
            receipts=valid_receipts(),
        )
