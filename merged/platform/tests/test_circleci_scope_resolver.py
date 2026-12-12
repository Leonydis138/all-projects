from __future__ import annotations

from uuid import uuid4

import pytest

from omnis.circleci_credential_exchange_runtime import (
    CircleCIScopeResolutionError,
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
