"""Read-only PostgreSQL schema and tenant-RLS readiness checks."""

from __future__ import annotations

from typing import Any, Callable

# Keep this contract aligned with migrations 001-021. All tenant-scoped
# engineering and replay-protection tables are required for production readiness.
_REQUIRED_RELATIONS = (
    ("evidence", False),
    ("audit_event", False),
    ("tenant", True),
    ("principal", False),
    ("tenant_membership", True),
    ("api_credential", True),
    ("tenant_evidence", True),
    ("tenant_audit_event", True),
    ("tenant_decision_rule", True),
    ("tenant_assistant_conversation", True),
    ("tenant_assistant_message", True),
    ("tenant_usage_policy", True),
    ("tenant_usage_minute", True),
    ("tenant_usage_event", True),
    ("tenant_engineering_job", True),
    ("tenant_engineering_validation", True),
    ("tenant_validation_nonce", True),
)

_SCHEMA_QUERY = """
WITH required(table_name, requires_rls) AS (
    VALUES
        ('evidence', false),
        ('audit_event', false),
        ('tenant', true),
        ('principal', false),
        ('tenant_membership', true),
        ('api_credential', true),
        ('tenant_evidence', true),
        ('tenant_audit_event', true),
        ('tenant_decision_rule', true),
        ('tenant_assistant_conversation', true),
        ('tenant_assistant_message', true),
        ('tenant_usage_policy', true),
        ('tenant_usage_minute', true),
        ('tenant_usage_event', true),
        ('tenant_engineering_job', true),
        ('tenant_engineering_validation', true),
        ('tenant_validation_nonce', true)
),
policy_summary AS (
    SELECT polrelid,
           count(*) > 0 AS policy_present,
           -- Every policy must be tenant-scoped. bool_or would incorrectly
           -- accept a broad permissive policy alongside a scoped policy.
           bool_and(
               (
                   COALESCE(pg_catalog.pg_get_expr(polqual, polrelid), '') || ' ' ||
                   COALESCE(pg_catalog.pg_get_expr(polwithcheck, polrelid), '')
               ) ~* 'current_setting\([^)]*omnis\.tenant_id'

           ) AS all_policies_tenant_scoped
    FROM pg_catalog.pg_policy
    GROUP BY polrelid
)
SELECT required.table_name,
       required.requires_rls,
       relation.oid IS NOT NULL AS present,
       COALESCE(relation.relrowsecurity, false) AS rls_enabled,
       COALESCE(relation.relforcerowsecurity, false) AS rls_forced,
       COALESCE(policy_summary.policy_present, false) AS policy_present,
       COALESCE(policy_summary.all_policies_tenant_scoped, false) AS tenant_scope_present
FROM required
LEFT JOIN pg_catalog.pg_class AS relation
  ON relation.oid = pg_catalog.to_regclass('omnis.' || required.table_name)
LEFT JOIN policy_summary ON policy_summary.polrelid = relation.oid
ORDER BY required.table_name
"""


def evaluate_schema_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Return a sanitized readiness result from PostgreSQL catalog rows."""
    expected = {item[0] for item in _REQUIRED_RELATIONS}
    required_rls = {name for name, required in _REQUIRED_RELATIONS if required}
    seen: set[str] = set()
    missing: set[str] = set()
    rls_not_forced: set[str] = set()
    policy_missing: set[str] = set()
    tenant_scope_missing: set[str] = set()
    duplicates: set[str] = set()

    for row in rows:
        name = row.get("table_name")
        if name not in expected:
            continue
        if name in seen:
            duplicates.add(name)
            continue
        seen.add(name)
        if not row.get("present"):
            missing.add(name)
        elif name in required_rls:
            if not (row.get("rls_enabled") and row.get("rls_forced")):
                rls_not_forced.add(name)
            if not row.get("policy_present"):
                policy_missing.add(name)
            elif not row.get("tenant_scope_present"):
                tenant_scope_missing.add(name)

    missing.update(expected - seen)
    return {
        "ready": not missing and not rls_not_forced and not policy_missing
                 and not tenant_scope_missing and not duplicates,
        "mode": "postgresql",
        "missing_relations": sorted(missing),
        "rls_not_forced": sorted(rls_not_forced),
        "rls_policy_missing": sorted(policy_missing),
        "tenant_scope_missing": sorted(tenant_scope_missing),
        "duplicate_catalog_rows": sorted(duplicates),
    }


def check_postgres_readiness(
    dsn: str,
    connect_factory: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Check connectivity, required relations, and forced tenant RLS.

    No schema changes are performed. The probe uses the same TLS and statement
    timeout policy as the application's other PostgreSQL adapters.
    """
    try:
        if connect_factory is None:
            from psycopg.rows import dict_row
            from .postgres_connection import connect_postgres

            connect = lambda: connect_postgres(dsn, dict_row, statement_timeout_ms=3000)
        else:
            connect = connect_factory
        with connect() as db:
            with db.cursor() as cur:
                cur.execute(_SCHEMA_QUERY)
                rows = cur.fetchall()
        return evaluate_schema_rows(rows)
    except Exception:
        return {"ready": False, "mode": "postgresql", "reason": "database_unavailable"}


_FAILURE_LIST_FIELDS = (
    "missing_relations",
    "rls_not_forced",
    "rls_policy_missing",
    "tenant_scope_missing",
    "duplicate_catalog_rows",
)


def readiness_summary(result: dict[str, Any]) -> dict[str, Any]:
    """Reduce a readiness result to operator-safe booleans and counts.

    Table names, DSNs, and driver error text stay out of the summary so the
    public health surface cannot reveal schema internals.
    """
    failed = sum(len(result.get(field) or ()) for field in _FAILURE_LIST_FIELDS)
    reachable = result.get("reason") != "database_unavailable"
    return {
        "ready": bool(result.get("ready")) and reachable,
        "database_reachable": reachable,
        "failed_checks": failed,
    }
