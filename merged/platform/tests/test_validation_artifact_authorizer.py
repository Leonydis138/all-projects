from uuid import uuid4

import pytest

from omnis.validation_artifact_authorizer import PostgresValidationArtifactAuthorizer


class FakeCursor:
    def __init__(self, result):
        self.result = result

    def fetchone(self):
        return (self.result,)


class FakeConnection:
    def __init__(self, result=True):
        self.result = result
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, query, params):
        self.calls.append((query, params))
        return FakeCursor(self.result)


def test_authorizer_calls_only_boolean_database_capability():
    attempt = str(uuid4())
    connection = FakeConnection(True)
    authorizer = PostgresValidationArtifactAuthorizer(
        connect_factory=lambda: connection
    )

    assert authorizer.authorize(worker_id="worker-17", attempt_id=attempt) is True
    assert connection.calls == [(
        "SELECT omnis.authorize_validation_artifact_transfer(%s, %s)",
        (attempt, "worker-17"),
    )]


def test_authorizer_verifies_download_against_persisted_receipt():
    attempt = str(uuid4())
    connection = FakeConnection(True)
    authorizer = PostgresValidationArtifactAuthorizer(connect_factory=lambda: connection)
    assert authorizer.verify_receipt(
        worker_id="worker-17", attempt_id=attempt, artifact_name="snapshot.tar",
        sha256="a" * 64, size_bytes=1024,
    ) is True
    assert connection.calls == [(
        "SELECT omnis.authorize_validation_artifact_receipt(%s, %s, %s, %s, %s)",
        (attempt, "worker-17", "snapshot.tar", "a" * 64, 1024),
    )]


@pytest.mark.parametrize("kwargs", [
    {"artifact_name": "unknown.bin", "sha256": "a" * 64, "size_bytes": 10},
    {"artifact_name": "patch.diff", "sha256": "bad", "size_bytes": 10},
    {"artifact_name": "patch.diff", "sha256": "a" * 64, "size_bytes": True},
    {"artifact_name": "patch.diff", "sha256": "a" * 64, "size_bytes": 0},
])
def test_authorizer_rejects_invalid_receipt_metadata_without_database(kwargs):
    connection = FakeConnection(True)
    authorizer = PostgresValidationArtifactAuthorizer(connect_factory=lambda: connection)
    assert authorizer.verify_receipt(
        worker_id="worker-17", attempt_id=str(uuid4()), **kwargs
    ) is False
    assert connection.calls == []


@pytest.mark.parametrize("result", [False, None, 1, "true"])
def test_authorizer_accepts_only_database_boolean_true(result):
    connection = FakeConnection(result)
    authorizer = PostgresValidationArtifactAuthorizer(
        connect_factory=lambda: connection
    )
    assert authorizer.authorize(
        worker_id="worker-17", attempt_id=str(uuid4())
    ) is False


@pytest.mark.parametrize("attempt", ["", "not-a-uuid", "A" * 36])
def test_authorizer_rejects_noncanonical_attempt_before_database_call(attempt):
    connection = FakeConnection(True)
    authorizer = PostgresValidationArtifactAuthorizer(
        connect_factory=lambda: connection
    )
    with pytest.raises(ValueError, match="canonical UUID"):
        authorizer.authorize(worker_id="worker-17", attempt_id=attempt)
    assert connection.calls == []


@pytest.mark.parametrize("worker", ["", " worker", "worker ", "bad\nworker", "x" * 129])
def test_invalid_worker_identity_is_denied_without_database_call(worker):
    connection = FakeConnection(True)
    authorizer = PostgresValidationArtifactAuthorizer(
        connect_factory=lambda: connection
    )
    assert authorizer.authorize(
        worker_id=worker, attempt_id=str(uuid4())
    ) is False
    assert connection.calls == []


def test_database_outage_propagates_for_http_boundary_to_fail_closed():
    class BrokenConnection(FakeConnection):
        def execute(self, query, params):
            raise RuntimeError("database unavailable")

    authorizer = PostgresValidationArtifactAuthorizer(
        connect_factory=lambda: BrokenConnection()
    )
    with pytest.raises(RuntimeError, match="database unavailable"):
        authorizer.authorize(worker_id="worker-17", attempt_id=str(uuid4()))


def test_migration_uses_narrow_security_definer_boolean_capability():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "034_validation_artifact_attempt_authorizer.sql"
    ).read_text(encoding="utf-8")
    assert "SECURITY DEFINER" in migration
    assert "SET search_path = pg_catalog" in migration
    assert "SET row_security = off" in migration
    assert "REVOKE ALL ON FUNCTION omnis.authorize_validation_artifact_transfer(UUID, TEXT) FROM PUBLIC" in migration
    assert "d.state IN ('published', 'running')" in migration
    assert "count(*) = 1" in migration
    assert "omnis_validation_artifact_service" in migration
    assert "GRANT SELECT" not in migration
    receipt_migration = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "037_verify_validation_artifact_receipts.sql"
    ).read_text(encoding="utf-8")
    assert "SECURITY DEFINER" in receipt_migration
    assert "SET row_security = off" in receipt_migration
    assert "omnis.tenant_validation_artifact_receipt" in receipt_migration
    assert "authorize_validation_artifact_receipt" in receipt_migration
