"""PostgreSQL-backed authorization for attempt-scoped artifact transfers.

The database function deliberately returns only a boolean. Tenant/job identifiers
are not accepted from the worker and are not exposed to the artifact service.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID


class PostgresValidationArtifactAuthorizer:
    """Resolve a worker/attempt pair through the protected dispatch ledger.

    connect_factory must connect as the separately provisioned,
    non-owner omnis_validation_artifact_service database role. Do not use
    the API role, scheduler, collector, a table owner, or a BYPASSRLS login.
    """

    def __init__(self, *, connect_factory: Callable[[], Any]) -> None:
        if not callable(connect_factory):
            raise ValueError("artifact authorizer connection factory is required")
        self.connect_factory = connect_factory

    @staticmethod
    def _canonical_attempt(attempt_id: str) -> str:
        if not isinstance(attempt_id, str):
            raise ValueError("attempt_id must be a canonical UUID")
        try:
            normalized = str(UUID(attempt_id))
        except (TypeError, ValueError, AttributeError):
            raise ValueError("attempt_id must be a canonical UUID") from None
        if normalized != attempt_id:
            raise ValueError("attempt_id must be a canonical UUID")
        return normalized

    def verify_receipt(
        self, *, worker_id: str, attempt_id: str, artifact_name: str,
        sha256: str, size_bytes: int,
    ) -> bool:
        """Require downloaded bytes to match their immutable upload receipt."""
        if (
            not isinstance(worker_id, str) or not worker_id
            or worker_id != worker_id.strip() or len(worker_id) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in worker_id)
            or artifact_name not in {"snapshot.tar", "patch.diff"}
            or not isinstance(sha256, str) or len(sha256) != 64
            or any(char not in "0123456789abcdef" for char in sha256)
            or isinstance(size_bytes, bool) or not isinstance(size_bytes, int)
            or not 1 <= size_bytes <= 134217728
        ):
            return False
        attempt = self._canonical_attempt(attempt_id)
        with self.connect_factory() as db:
            row = db.execute(
                "SELECT omnis.authorize_validation_artifact_receipt(%s, %s, %s, %s, %s)",
                (attempt, worker_id, artifact_name, sha256, size_bytes),
            ).fetchone()
        return bool(row and row[0] is True)

    def authorize(self, *, worker_id: str, attempt_id: str) -> bool:
        if (
            not isinstance(worker_id, str)
            or not worker_id
            or worker_id != worker_id.strip()
            or len(worker_id) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in worker_id)
        ):
            return False
        attempt = self._canonical_attempt(attempt_id)
        # Connection/SQL errors intentionally propagate. The HTTP boundary maps
        # them to 503 and does not convert infrastructure failures into denial.
        with self.connect_factory() as db:
            row = db.execute(
                "SELECT omnis.authorize_validation_artifact_transfer(%s, %s)",
                (attempt, worker_id),
            ).fetchone()
        return bool(row and row[0] is True)
