"""Append-only tenant-scoped persistence for CodeEvolve analysis results."""
from __future__ import annotations

import json
from typing import Any, Callable
from uuid import UUID


class TenantCodeAnalysisError(ValueError):
    """Invalid code-analysis record or lookup."""


class TenantCodeAnalysisUnavailable(RuntimeError):
    """Durable code-analysis storage is unavailable."""


class TenantCodeAnalysisStore:
    def __init__(self, dsn: str, connect_factory: Callable[[], Any] | None = None):
        if not isinstance(dsn, str) or not dsn.strip():
            raise TenantCodeAnalysisUnavailable("PostgreSQL tenant code analysis is not configured")
        self.dsn, self.connect_factory = dsn, connect_factory

    def _connect(self):
        if self.connect_factory:
            return self.connect_factory()
        try:
            from psycopg.rows import dict_row
            from .postgres_connection import connect_postgres
            return connect_postgres(self.dsn, dict_row, statement_timeout_ms=8000)
        except Exception as exc:
            raise TenantCodeAnalysisUnavailable("tenant code-analysis storage is unavailable") from exc

    @staticmethod
    def _uuid(value: str, field: str) -> str:
        try:
            return str(UUID(str(value)))
        except (ValueError, TypeError, AttributeError) as exc:
            raise TenantCodeAnalysisError(f"{field} must be a UUID") from exc

    @staticmethod
    def _decode(row: dict[str, Any]) -> dict[str, Any]:
        result = row["analysis"]
        if isinstance(result, str):
            result = json.loads(result)
        return {
            "analysis_id": str(row["analysis_id"]),
            "tenant_id": str(row["tenant_id"]),
            "created_by": str(row["created_by"]),
            "created_at": row["created_at"].isoformat(),
            "analysis": result,
        }

    @staticmethod
    def _scope(cur, tenant: str, actor: str) -> None:
        cur.execute("SELECT set_config('omnis.tenant_id', %s, true)", (tenant,))
        cur.execute("SELECT set_config('omnis.principal_id', %s, true)", (actor,))

    def create(self, tenant_id: str, actor_id: str, analysis: dict[str, Any], audit_log) -> dict[str, Any]:
        tenant = self._uuid(tenant_id, "tenant_id")
        actor = self._uuid(actor_id, "actor_id")
        if not isinstance(analysis, dict) or analysis.get("analysis_mode") != "static_findings_only":
            raise TenantCodeAnalysisError("analysis must be a static findings result")
        encoded = json.dumps(analysis, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        try:
            with self._connect() as db:
                with db.cursor() as cur:
                    self._scope(cur, tenant, actor)
                    cur.execute(
                        """INSERT INTO omnis.tenant_code_analysis
                           (tenant_id, created_by, source_sha256, filename, language, analysis)
                           VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                           RETURNING analysis_id, tenant_id, created_by, created_at, analysis""",
                        (tenant, actor, analysis["source_sha256"], analysis["filename"],
                         analysis["language"], encoded),
                    )
                    result = self._decode(cur.fetchone())
                    audit_log.record_in_transaction(
                        db, "tenant.code_analysis.created",
                        {"tenant_id": tenant, "analysis_id": result["analysis_id"],
                         "source_sha256": analysis["source_sha256"],
                         "language": analysis["language"], "finding_count": len(analysis["findings"])},
                        actor=actor,
                    )
                    return result
        except TenantCodeAnalysisError:
            raise
        except Exception as exc:
            raise TenantCodeAnalysisUnavailable("tenant code-analysis write failed") from exc

    def list(self, tenant_id: str, actor_id: str, limit: int = 50) -> list[dict[str, Any]]:
        tenant = self._uuid(tenant_id, "tenant_id")
        actor = self._uuid(actor_id, "actor_id")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise TenantCodeAnalysisError("limit must be between 1 and 100")
        try:
            with self._connect() as db:
                with db.cursor() as cur:
                    self._scope(cur, tenant, actor)
                    cur.execute(
                        """SELECT analysis_id, tenant_id, created_by, created_at, analysis
                           FROM omnis.tenant_code_analysis
                           WHERE tenant_id = %s
                           ORDER BY created_at DESC, analysis_id
                           LIMIT %s""",
                        (tenant, limit),
                    )
                    return [self._decode(row) for row in cur.fetchall()]
        except TenantCodeAnalysisError:
            raise
        except Exception as exc:
            raise TenantCodeAnalysisUnavailable("tenant code-analysis read failed") from exc
