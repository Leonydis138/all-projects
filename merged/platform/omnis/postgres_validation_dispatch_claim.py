"""Narrow PostgreSQL capability for a worker to claim one attempt by UUID.

The connection role receives EXECUTE on a SECURITY DEFINER function only. It
has no direct SELECT or UPDATE privileges on worker-control tables.
"""
from __future__ import annotations

from typing import Any, Callable
from uuid import UUID


class ValidationDispatchAttemptClaimError(ValueError):
    """A claim-by-attempt request is malformed or not available."""


class PostgresValidationDispatchAttemptClaimLedger:
    """Claim exactly one published dispatch by attempt and authenticated worker."""

    def __init__(self, dsn: str, *, connect_factory: Callable[[], Any] | None = None):
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValidationDispatchAttemptClaimError("worker claim database DSN is required")
        self.dsn = dsn
        self.connect_factory = connect_factory

    def _connect(self):
        if self.connect_factory is not None:
            return self.connect_factory()
        try:
            from psycopg.rows import dict_row
            from .postgres_connection import connect_postgres
            return connect_postgres(self.dsn, dict_row, statement_timeout_ms=5000)
        except Exception:
            raise RuntimeError("worker dispatch claim capability is unavailable") from None

    @staticmethod
    def _uuid(value: str, field: str) -> str:
        if not isinstance(value, str):
            raise ValidationDispatchAttemptClaimError(f"{field} must be a canonical UUID")
        try:
            normalized = str(UUID(value))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValidationDispatchAttemptClaimError(
                f"{field} must be a canonical UUID"
            ) from exc
        if normalized != value:
            raise ValidationDispatchAttemptClaimError(f"{field} must be a canonical UUID")
        return normalized

    @staticmethod
    def _worker(value: str) -> str:
        import re
        if not isinstance(value, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value
        ):
            raise ValidationDispatchAttemptClaimError("authenticated worker identity is invalid")
        return value

    def claim_for_worker_by_attempt(
        self, *, attempt_id: str, worker_id: str
    ) -> dict[str, Any]:
        attempt = self._uuid(attempt_id, "attempt_id")
        worker = self._worker(worker_id)
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM omnis.claim_validation_dispatch_by_attempt(%s, %s)",
                (attempt, worker),
            ).fetchone()
        if not isinstance(row, dict) or row.get("state") != "running":
            raise ValidationDispatchAttemptClaimError(
                "dispatch is unavailable, already claimed, or not assigned to this worker"
            )
        return {
            "tenant_id": str(row["tenant_id"]),
            "job_id": str(row["job_id"]),
            "attempt_id": str(row["attempt_id"]),
            "worker_id": row["worker_id"],
            "manifest_sha256": str(row["manifest_sha256"]).strip(),
            "signed_manifest": row["signed_manifest"],
            "state": row["state"],
        }
