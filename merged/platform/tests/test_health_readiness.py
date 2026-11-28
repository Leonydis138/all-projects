"""Operator-safe /health/readiness contract: no DSNs, table names, or driver errors."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from omnis import api, config
from omnis.postgres_readiness import readiness_summary

SECRET_DSN = "postgresql://svc:hunter2@db.internal:5432/omnis"
SECRET_ERROR = 'relation "omnis.tenant_validation_nonce" does not exist'

c = TestClient(api.app, headers={"Authorization": "Bearer test-token"})


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(config, "API_TOKEN", "test-token")
    api._READINESS_CACHE["checked_at"] = 0.0
    api._READINESS_CACHE["response"] = None
    monkeypatch.setattr(config, "DATABASE_URL", "")


def _set_db(monkeypatch, result=None, raises=None):
    monkeypatch.setattr(config, "DATABASE_URL", SECRET_DSN)

    def fake_check(dsn):
        assert dsn == SECRET_DSN
        if raises is not None:
            raise raises
        return result

    monkeypatch.setattr(api, "check_postgres_readiness", fake_check)


def test_readiness_reports_not_configured_without_database(monkeypatch):
    response = c.get("/health/readiness")
    assert response.status_code == 503
    assert response.json() == {"status": "not_configured", "database": {"ready": False}}


def test_readiness_ready_when_schema_checks_pass(monkeypatch):
    _set_db(monkeypatch, {"ready": True, "mode": "postgresql", "missing_relations": []})
    response = c.get("/health/readiness")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "database": {"ready": True, "database_reachable": True, "failed_checks": 0},
    }


def test_readiness_counts_failures_without_naming_tables(monkeypatch):
    result = {
        "ready": False,
        "mode": "postgresql",
        "missing_relations": ["tenant_validation_nonce"],
        "rls_not_forced": ["tenant_engineering_job"],
        "rls_policy_missing": [],
        "tenant_scope_missing": [],
        "duplicate_catalog_rows": [],
    }
    _set_db(monkeypatch, result)
    response = c.get("/health/readiness")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["database"] == {"ready": False, "database_reachable": True, "failed_checks": 2}
    assert "tenant_validation_nonce" not in response.text
    assert "tenant_engineering_job" not in response.text


def test_readiness_unreachable_database_hides_driver_error(monkeypatch):
    _set_db(monkeypatch, raises=RuntimeError(SECRET_ERROR))
    response = c.get("/health/readiness")
    assert response.status_code == 503
    assert response.json()["database"] == {"ready": False, "database_reachable": False, "failed_checks": 0}
    for leaked in (SECRET_DSN, "hunter2", "db.internal", SECRET_ERROR, "tenant_validation_nonce"):
        assert leaked not in response.text


def test_readiness_unreachable_result_hides_reason(monkeypatch):
    _set_db(monkeypatch, {"ready": False, "mode": "postgresql", "reason": "database_unavailable"})
    response = c.get("/health/readiness")
    assert response.status_code == 503
    assert response.json()["database"]["database_reachable"] is False
    assert "database_unavailable" not in response.text


def test_readiness_summary_never_returns_lists():
    summary = readiness_summary({"ready": False, "missing_relations": ["a", "b"]})
    assert summary == {"ready": False, "database_reachable": True, "failed_checks": 2}
    assert all(not isinstance(v, (list, dict)) for v in summary.values())


def test_health_payload_unchanged_by_readiness_endpoint():
    api._health_cache["checked_at"] = 0.0
    api._health_cache["response"] = None
    body = c.get("/health").json()
    assert set(body) == {"status", "version", "sources_present", "audit_chain_valid",
                         "evidence_ledger", "assistant_configured"}
