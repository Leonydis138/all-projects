from __future__ import annotations

import sys
import types

import pytest


def test_owner_credential_issuer_rejects_non_uuid_tenant(monkeypatch):
    from omnis import issue_owner_credential

    monkeypatch.setattr(
        sys, "argv",
        ["issue_owner_credential", "--tenant-id", "not-a-uuid", "--email", "owner@example.test"],
    )
    with pytest.raises(SystemExit, match="--tenant-id must be a UUID"):
        issue_owner_credential.main()


def test_owner_credential_issuer_prints_token_only_after_success(monkeypatch, capsys):
    from omnis import issue_owner_credential
    import omnis.postgres_connection as postgres_connection
    import omnis.tenant_admin as tenant_admin
    import omnis.postgres_tenant_audit as tenant_audit

    tenant_id = "5a5c20af-b1f0-4c97-8917-169011ed294b"
    principal_id = "af2e2f50-0e38-48ac-95c9-f2807eb5eb87"
    issued_token = "omnis_live_" + "X" * 48
    calls = {}

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params):
            calls["query"] = " ".join(query.split())
            calls["params"] = params

        def fetchone(self):
            return {"principal_id": principal_id}

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return Cursor()

    class FakeStore:
        def __init__(self, dsn, pepper):
            calls["store"] = (dsn, pepper)

        def issue_credential(self, **kwargs):
            calls["issue"] = kwargs
            return {
                "credential_id": "e3b2c9c8-17b3-49c4-a92c-4c54a94cb1a4",
                "principal_id": principal_id,
                "label": kwargs["label"],
                "expires_at": "2027-02-01T00:00:00+00:00",
                "api_token_once": issued_token,
            }

    fake_rows = types.ModuleType("psycopg.rows")
    fake_rows.dict_row = object()
    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.__path__ = []
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.rows", fake_rows)
    monkeypatch.setattr(postgres_connection, "connect_postgres",
                        lambda dsn, row_factory, statement_timeout_ms: Connection())
    monkeypatch.setattr(tenant_admin, "TenantAdminStore", FakeStore)
    monkeypatch.setattr(tenant_audit, "PostgresTenantAuditLog", lambda dsn: object())

    monkeypatch.setenv("OMNIS_PROVISIONING_DATABASE_URL", "postgresql://provisioner@localhost/neondb")
    monkeypatch.setenv("OMNIS_API_KEY_PEPPER", "p" * 48)
    monkeypatch.setattr(
        sys, "argv",
        ["issue_owner_credential", "--tenant-id", tenant_id,
         "--email", "OWNER@example.test", "--label", "initial-owner",
         "--expires-in-days", "90"],
    )

    assert issue_owner_credential.main() == 0
    output = capsys.readouterr().out
    assert issued_token in output
    assert principal_id in output
    assert calls["params"] == (tenant_id, "owner@example.test")
    assert calls["store"] == (
        "postgresql://provisioner@localhost/neondb", "p" * 48,
    )
    assert calls["issue"]["tenant_id"] == tenant_id
    assert calls["issue"]["principal_id"] == principal_id
    assert calls["issue"]["actor_id"] == principal_id
    assert calls["issue"]["actor_role"] == "owner"
    assert calls["issue"]["expires_in_days"] == 90
    assert "postgresql://" not in output
