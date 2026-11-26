from omnis.postgres_readiness import (
    _REQUIRED_RELATIONS,
    _SCHEMA_QUERY,
    check_postgres_readiness,
    evaluate_schema_rows,
)


REQUIRED = list(_REQUIRED_RELATIONS)


def _healthy_rows():
    return [
        {"table_name": name, "requires_rls": required_rls, "present": True,
         "rls_enabled": required_rls, "rls_forced": required_rls,
         "policy_present": required_rls, "tenant_scope_present": required_rls}
        for name, required_rls in REQUIRED
    ]


def test_schema_readiness_requires_every_relation_and_forced_tenant_rls():
    result = evaluate_schema_rows(_healthy_rows())
    assert result == {
        "ready": True, "mode": "postgresql",
        "missing_relations": [], "rls_not_forced": [],
        "rls_policy_missing": [], "tenant_scope_missing": [],
        "duplicate_catalog_rows": [],
    }


def test_schema_readiness_covers_engineering_job_and_validation_migrations():
    names = {name for name, _ in _REQUIRED_RELATIONS}
    assert "tenant_engineering_job" in names
    assert "tenant_engineering_validation" in names


def test_schema_readiness_reports_missing_migration_objects():
    rows = [row for row in _healthy_rows() if row["table_name"] != "tenant_usage_event"]
    result = evaluate_schema_rows(rows)
    assert result["ready"] is False
    assert result["missing_relations"] == ["tenant_usage_event"]


def test_schema_readiness_rejects_tenant_tables_without_forced_rls():
    rows = _healthy_rows()
    row = next(row for row in rows if row["table_name"] == "tenant_membership")
    row["rls_forced"] = False
    result = evaluate_schema_rows(rows)
    assert result["ready"] is False
    assert result["rls_not_forced"] == ["tenant_membership"]


def test_schema_readiness_rejects_rls_disabled_even_when_force_flag_is_set():
    rows = _healthy_rows()
    row = next(row for row in rows if row["table_name"] == "tenant_evidence")
    row["rls_enabled"] = False
    result = evaluate_schema_rows(rows)
    assert result["ready"] is False
    assert result["rls_not_forced"] == ["tenant_evidence"]


def test_schema_readiness_ignores_unexpected_catalog_rows():
    rows = _healthy_rows() + [
        {"table_name": "unrelated_table", "present": False, "requires_rls": True}
    ]
    assert evaluate_schema_rows(rows)["ready"] is True


def test_schema_readiness_fails_closed_on_duplicate_catalog_rows():
    rows = _healthy_rows()
    rows.append(dict(rows[0]))
    result = evaluate_schema_rows(rows)
    assert result["ready"] is False
    assert result["duplicate_catalog_rows"] == ["evidence"]


def test_catalog_query_covers_the_declared_schema_contract():
    for name, _requires_rls in _REQUIRED_RELATIONS:
        assert f"('{name}'," in _SCHEMA_QUERY
    assert "pg_catalog.pg_class" in _SCHEMA_QUERY
    assert "relrowsecurity" in _SCHEMA_QUERY
    assert "relforcerowsecurity" in _SCHEMA_QUERY
    assert "pg_catalog.pg_policy" in _SCHEMA_QUERY
    assert "bool_and(" in _SCHEMA_QUERY
    assert "current_setting" in _SCHEMA_QUERY
    assert "~*" in _SCHEMA_QUERY and "omnis.tenant_id" in _SCHEMA_QUERY


def test_readiness_probe_uses_injected_connection_and_returns_catalog_result():
    expected = _healthy_rows()

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, query):
            assert "pg_catalog.pg_class" in query

        def fetchall(self):
            return expected

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def cursor(self):
            return Cursor()

    result = check_postgres_readiness("unused-dsn", connect_factory=Connection)
    assert result["ready"] is True


def test_readiness_probe_fails_closed_without_leaking_database_exception():
    def unavailable():
        raise RuntimeError("private DSN and database password")

    result = check_postgres_readiness("unused-dsn", connect_factory=unavailable)
    assert result == {
        "ready": False, "mode": "postgresql", "reason": "database_unavailable"
    }
    assert "password" not in str(result)


def test_schema_readiness_rejects_missing_tenant_rls_policy():
    rows = _healthy_rows()
    row = next(row for row in rows if row["table_name"] == "tenant_membership")
    row["policy_present"] = False
    result = evaluate_schema_rows(rows)
    assert result["ready"] is False
    assert result["rls_policy_missing"] == ["tenant_membership"]


def test_schema_readiness_rejects_policy_without_tenant_context():
    rows = _healthy_rows()
    row = next(row for row in rows if row["table_name"] == "tenant_evidence")
    row["tenant_scope_present"] = False
    result = evaluate_schema_rows(rows)
    assert result["ready"] is False
    assert result["tenant_scope_missing"] == ["tenant_evidence"]
