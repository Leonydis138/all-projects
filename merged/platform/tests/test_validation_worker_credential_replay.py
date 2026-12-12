from pathlib import Path
from uuid import uuid4

import pytest

from omnis.validation_worker_credentials import PostgresWorkerCredentialReplayGuard


class Cursor:
    def __init__(self, value):
        self.value = value

    def fetchone(self):
        return (self.value,)


class Connection:
    def __init__(self, value=True):
        self.value = value
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, query, params):
        self.calls.append((query, params))
        return Cursor(self.value)


def test_postgres_guard_uses_only_boolean_capability():
    from datetime import datetime, timedelta, timezone

    token_id = str(uuid4())
    expires = datetime.now(timezone.utc) + timedelta(minutes=2)
    db = Connection(True)
    guard = PostgresWorkerCredentialReplayGuard(connect_factory=lambda: db)

    assert guard.consume(token_id=token_id, expires_at=expires) is True
    assert db.calls == [(
        "SELECT omnis.consume_validation_worker_credential(%s, %s)",
        (token_id, expires),
    )]


@pytest.mark.parametrize("result", [False, None, 1, "true"])
def test_postgres_guard_accepts_only_boolean_true(result):
    from datetime import datetime, timedelta, timezone

    db = Connection(result)
    guard = PostgresWorkerCredentialReplayGuard(connect_factory=lambda: db)
    assert guard.consume(
        token_id=str(uuid4()),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
    ) is False


def test_postgres_guard_rejects_noncanonical_token_without_database_call():
    from datetime import datetime, timedelta, timezone

    db = Connection(True)
    guard = PostgresWorkerCredentialReplayGuard(connect_factory=lambda: db)
    assert guard.consume(
        token_id="A" * 36,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
    ) is False
    assert db.calls == []


def test_replay_migration_is_narrow_and_durable():
    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "038_worker_credential_replay_protection.sql"
    ).read_text(encoding="utf-8")
    assert "PRIMARY KEY (token_id)" in migration
    assert "SECURITY DEFINER" in migration
    assert "SET search_path = pg_catalog" in migration
    assert "SET row_security = off" in migration
    assert "ON CONFLICT (token_id) DO NOTHING" in migration
    assert "REVOKE ALL ON FUNCTION omnis.consume_validation_worker_credential(UUID, TIMESTAMPTZ) FROM PUBLIC" in migration
    assert "GRANT EXECUTE ON FUNCTION omnis.consume_validation_worker_credential(UUID, TIMESTAMPTZ) TO omnis_app" in migration
    assert "GRANT EXECUTE ON FUNCTION omnis.consume_validation_worker_credential(UUID, TIMESTAMPTZ) TO omnis_validation_collector" in migration
    assert "GRANT SELECT" not in migration


def test_postgres_guard_propagates_database_outage_for_fail_closed_verification():
    from datetime import datetime, timedelta, timezone

    class BrokenConnection(Connection):
        def execute(self, query, params):
            raise RuntimeError("database unavailable")

    guard = PostgresWorkerCredentialReplayGuard(
        connect_factory=lambda: BrokenConnection()
    )
    with pytest.raises(RuntimeError, match="database unavailable"):
        guard.consume(
            token_id=str(uuid4()),
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
        )
