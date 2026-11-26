"""Readiness contract tests for required PostgreSQL tenant relations."""

from __future__ import annotations

from omnis.postgres_readiness import _REQUIRED_RELATIONS, _SCHEMA_QUERY, evaluate_schema_rows


def _healthy_rows():
    return [
        {
            "table_name": name,
            "requires_rls": requires_rls,
            "present": True,
            "rls_enabled": requires_rls,
            "rls_forced": requires_rls,
            "policy_present": requires_rls,
            "tenant_scope_present": requires_rls,
        }
        for name, requires_rls in _REQUIRED_RELATIONS
    ]


def test_nonce_registry_is_a_required_forced_rls_relation():
    names = {name for name, _ in _REQUIRED_RELATIONS}
    assert "tenant_validation_nonce" in names
    assert "tenant_validation_nonce" in _SCHEMA_QUERY
    assert evaluate_schema_rows(_healthy_rows())["ready"] is True


def test_readiness_fails_when_nonce_registry_is_missing():
    rows = [row for row in _healthy_rows() if row["table_name"] != "tenant_validation_nonce"]
    result = evaluate_schema_rows(rows)

    assert result["ready"] is False
    assert result["missing_relations"] == ["tenant_validation_nonce"]


def test_readiness_fails_when_nonce_registry_rls_is_not_forced():
    rows = _healthy_rows()
    nonce = next(row for row in rows if row["table_name"] == "tenant_validation_nonce")
    nonce["rls_forced"] = False

    result = evaluate_schema_rows(rows)

    assert result["ready"] is False
    assert result["rls_not_forced"] == ["tenant_validation_nonce"]


def test_readiness_fails_when_nonce_registry_policy_is_not_tenant_scoped():
    rows = _healthy_rows()
    nonce = next(row for row in rows if row["table_name"] == "tenant_validation_nonce")
    nonce["tenant_scope_present"] = False

    result = evaluate_schema_rows(rows)

    assert result["ready"] is False
    assert result["tenant_scope_missing"] == ["tenant_validation_nonce"]
