from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest

from omnis.postgres_circleci_pipeline_dispatch import (
    CircleCIPipelineDispatchLedgerError,
    PostgresCircleCIPipelineDispatchLedger,
)
from omnis.circleci_credential_exchange_runtime import (
    CircleCIScopeDatabaseUnavailable,
    CircleCIScopeResolutionError,
    PostgresCircleCIExchangeLedger,
    PostgresCircleCIScopeResolver,
)

ATTEMPT = str(uuid4())
PROJECT = str(uuid4())
DEFINITION = str(uuid4())
TENANT = str(uuid4())
PRINCIPAL = str(uuid4())
WORKER = "omnis-circleci-worker"


class _Cursor:
    def __init__(self, row):
        self.row = row
        self.sql = None
        self.params = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, params):
        self.sql = sql
        self.params = params

    def fetchone(self):
        return self.row


class _Connection:
    def __init__(self, row):
        self._cursor = _Cursor(row)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self._cursor


def test_scope_resolver_uses_verified_attempt_and_pinned_circleci_identity():
    connection = _Connection({"tenant_id": TENANT, "principal_id": PRINCIPAL})
    resolver = PostgresCircleCIScopeResolver(connect_factory=lambda: connection)

    scope = resolver.resolve(
        attempt_id=ATTEMPT,
        project_id=PROJECT,
        project_slug="gh/Leonydis138/all-projects",
        pipeline_definition_id=DEFINITION,
        worker_id=WORKER,
    )

    assert scope == {"tenant_id": TENANT, "principal_id": PRINCIPAL}
    assert "omnis.resolve_circleci_exchange_scope" in connection._cursor.sql
    assert connection._cursor.params == (
        ATTEMPT,
        PROJECT,
        "gh/Leonydis138/all-projects",
        DEFINITION,
        WORKER,
    )


def test_scope_resolver_fails_closed_when_no_active_dispatch_matches():
    connection = _Connection(None)
    resolver = PostgresCircleCIScopeResolver(connect_factory=lambda: connection)

    with pytest.raises(CircleCIScopeResolutionError, match="not authorized"):
        resolver.resolve(
            attempt_id=ATTEMPT,
            project_id=PROJECT,
            project_slug="gh/Leonydis138/all-projects",
            pipeline_definition_id=DEFINITION,
            worker_id=WORKER,
        )


def test_scope_resolver_rejects_untrusted_project_slug_before_database_lookup():
    called = False

    def connect():
        nonlocal called
        called = True
        return _Connection({"tenant_id": TENANT, "principal_id": PRINCIPAL})

    resolver = PostgresCircleCIScopeResolver(connect_factory=connect)
    with pytest.raises(CircleCIScopeResolutionError, match="project scope"):
        resolver.resolve(
            attempt_id=ATTEMPT,
            project_id=PROJECT,
            project_slug="attacker.example/owner/repo",
            pipeline_definition_id=DEFINITION,
            worker_id=WORKER,
        )
    assert called is False


def test_dispatch_ledger_persists_principal_and_accepts_provider_qualified_sources():
    now = datetime.now(timezone.utc)
    row = {
        "dispatch_id": str(uuid4()),
        "tenant_id": TENANT,
        "principal_id": PRINCIPAL,
        "attempt_id": ATTEMPT,
        "circleci_project_id": PROJECT,
        "circleci_project_slug": "gh/Leonydis138/all-projects",
        "pipeline_definition_id": DEFINITION,
        "checkout_source": "github.com/Leonydis138/all-projects",
        "checkout_ref": "refs/heads/main",
        "config_source": "github.com/Leonydis138/all-projects",
        "config_ref": "refs/heads/main",
        "snapshot_sha256": "a" * 64,
        "patch_sha256": "b" * 64,
        "request_fingerprint": "c" * 64,
        "state": "prepared",
        "circleci_pipeline_id": None,
        "failure_code": None,
        "created_at": now,
        "triggering_at": None,
        "triggered_at": None,
    }

    class Cursor:
        def __init__(self):
            self.insert_sql = None
            self.insert_params = None

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, sql, params):
            if "INSERT INTO omnis.tenant_circleci_pipeline_dispatch" in sql:
                self.insert_sql = sql
                self.insert_params = params

        def fetchone(self):
            return row

    class Connection:
        def __init__(self):
            self._cursor = Cursor()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def cursor(self):
            return self._cursor

    connection = Connection()
    ledger = PostgresCircleCIPipelineDispatchLedger(
        "postgresql://omnis_validation_scheduler_login:secret@db.example/omnis",
        connect_factory=lambda: connection,
    )
    result = ledger.prepare(
        tenant_id=TENANT,
        principal_id=PRINCIPAL,
        attempt_id=ATTEMPT,
        project_id=PROJECT,
        project_slug="gh/Leonydis138/all-projects",
        pipeline_definition_id=DEFINITION,
        checkout_source="github.com/Leonydis138/all-projects",
        checkout_ref="refs/heads/main",
        config_source="github.com/Leonydis138/all-projects",
        config_ref="refs/heads/main",
        snapshot_sha256="a" * 64,
        patch_sha256="b" * 64,
    )
    assert result["principal_id"] == PRINCIPAL
    assert "(tenant_id, principal_id, attempt_id" in connection._cursor.insert_sql
    assert connection._cursor.insert_params[1] == PRINCIPAL


def test_dispatch_ledger_rejects_untrusted_source_host_before_database_access():
    called = False

    def connect():
        nonlocal called
        called = True
        raise AssertionError("database must not be accessed")

    ledger = PostgresCircleCIPipelineDispatchLedger(
        "postgresql://omnis_validation_scheduler_login:secret@db.example/omnis",
        connect_factory=connect,
    )
    with pytest.raises(CircleCIPipelineDispatchLedgerError, match="checkout_source"):
        ledger.prepare(
            tenant_id=TENANT,
            principal_id=PRINCIPAL,
            attempt_id=ATTEMPT,
            project_id=PROJECT,
            project_slug="gh/Leonydis138/all-projects",
            pipeline_definition_id=DEFINITION,
            checkout_source="attacker.example/Leonydis138/all-projects",
            checkout_ref="refs/heads/main",
            config_source="github.com/Leonydis138/all-projects",
            config_ref="refs/heads/main",
            snapshot_sha256="a" * 64,
            patch_sha256="b" * 64,
        )
    assert called is False


def test_scope_resolver_distinguishes_database_outage_from_unauthorized_attempt():
    def unavailable():
        raise RuntimeError("private connection detail must not escape")

    resolver = PostgresCircleCIScopeResolver(connect_factory=unavailable)
    with pytest.raises(CircleCIScopeDatabaseUnavailable, match="unavailable") as error:
        resolver.resolve(
            attempt_id=ATTEMPT,
            project_id=PROJECT,
            project_slug="gh/Leonydis138/all-projects",
            pipeline_definition_id=DEFINITION,
            worker_id=WORKER,
        )
    assert "private connection detail" not in str(error.value)


def test_exchange_ledger_reads_only_the_narrow_authorization_function():
    row = {
        "tenant_id": TENANT,
        "principal_id": PRINCIPAL,
        "attempt_id": ATTEMPT,
        "circleci_project_id": PROJECT,
        "circleci_project_slug": "gh/Leonydis138/all-projects",
        "state": "triggered",
        "circleci_pipeline_id": str(uuid4()),
        "worker_id": WORKER,
        "parent_attempt_state": "published",
    }
    connection = _Connection(row)
    ledger = PostgresCircleCIExchangeLedger(
        connect_factory=lambda: connection,
        project_id=PROJECT,
        project_slug="gh/Leonydis138/all-projects",
        pipeline_definition_id=DEFINITION,
        worker_id=WORKER,
    )

    result = ledger.get(
        tenant_id=TENANT,
        principal_id=PRINCIPAL,
        attempt_id=ATTEMPT,
    )

    assert result["tenant_id"] == TENANT
    assert result["principal_id"] == PRINCIPAL
    assert result["circleci_pipeline_id"] == row["circleci_pipeline_id"]
    assert "omnis.get_circleci_attempt_authorization_record" in connection._cursor.sql
    assert connection._cursor.params == (
        TENANT,
        PRINCIPAL,
        ATTEMPT,
        PROJECT,
        "gh/Leonydis138/all-projects",
        DEFINITION,
        WORKER,
    )


def test_exchange_ledger_returns_no_record_for_unresolved_attempt():
    connection = _Connection(None)
    ledger = PostgresCircleCIExchangeLedger(
        connect_factory=lambda: connection,
        project_id=PROJECT,
        project_slug="gh/Leonydis138/all-projects",
        pipeline_definition_id=DEFINITION,
        worker_id=WORKER,
    )
    assert ledger.get(
        tenant_id=TENANT,
        principal_id=PRINCIPAL,
        attempt_id=ATTEMPT,
    ) is None
