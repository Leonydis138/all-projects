"""PostgreSQL persistence adapter for the single-use validation dispatch ledger."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Mapping
import re
from uuid import UUID

from .validation_protocol import canonical_json, sha256_hex


_TERMINAL = {"passed", "failed", "blocked", "cancelled", "timed_out", "infrastructure_error"}
_STATES = {"prepared", "publishing", "published", "running", *_TERMINAL, "abandoned"}


class ValidationDispatchLedgerError(ValueError):
    """A dispatch ledger operation is malformed or violates its lifecycle."""


class PostgresValidationDispatchLedger:
    """Tenant-scoped persistence for signed manifests and broker lifecycle.

    Use a dedicated scheduler DSN. The caller must provide the active tenant
    and scheduler principal on every operation; neither is inferred from a
    manifest or accepted from a queue message. This adapter never publishes
    to a broker and never retries an uncertain publication.
    """

    def __init__(self, dsn: str, *, connect_factory: Callable[[], Any] | None = None):
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValidationDispatchLedgerError("dispatch ledger DSN is required")
        self.dsn = dsn
        self._connect_factory = connect_factory

    def _connect(self):
        if self._connect_factory is not None:
            return self._connect_factory()
        try:
            from psycopg.rows import dict_row
            from .postgres_connection import connect_postgres
            return connect_postgres(self.dsn, dict_row, statement_timeout_ms=5000)
        except Exception as exc:
            raise RuntimeError("validation dispatch ledger is unavailable") from exc

    @staticmethod
    def _uuid(value: str, field: str) -> str:
        if not isinstance(value, str):
            raise ValidationDispatchLedgerError(f"{field} must be a canonical UUID")
        try:
            normalized = str(UUID(value))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValidationDispatchLedgerError(f"{field} must be a canonical UUID") from exc
        if normalized != value:
            raise ValidationDispatchLedgerError(f"{field} must be a canonical UUID")
        return normalized

    @staticmethod
    def _worker(value: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value):
            raise ValidationDispatchLedgerError("worker_id is invalid")
        return value

    @staticmethod
    def _scope(cur, tenant_id: str, principal_id: str) -> None:
        cur.execute("SELECT set_config('omnis.tenant_id', %s, true)", (tenant_id,))
        cur.execute("SELECT set_config('omnis.principal_id', %s, true)", (principal_id,))

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    def get(self, *, tenant_id: str, principal_id: str, attempt_id: str) -> dict[str, Any]:
        """Read one tenant-scoped dispatch lifecycle record without mutation."""
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        attempt = self._uuid(attempt_id, "attempt_id")
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, principal)
                cur.execute(
                    """SELECT dispatch_id, tenant_id, job_id, attempt_id, worker_id,
                              manifest_sha256, state, broker_message_id, created_at,
                              publishing_at, published_at, started_at, completed_at,
                              failure_code
                       FROM omnis.tenant_validation_dispatch
                       WHERE tenant_id=%s AND attempt_id=%s""",
                    (tenant, attempt),
                )
                row = cur.fetchone()
                if row is None:
                    raise ValidationDispatchLedgerError("dispatch attempt does not exist")
        return {
            key: (str(value) if key in {
                "dispatch_id", "tenant_id", "job_id", "attempt_id"
            } else value)
            for key, value in row.items()
        }

    def prepare(self, *, tenant_id: str, principal_id: str, job_id: str,
                worker_id: str, signed_manifest: Mapping[str, Any]) -> dict[str, Any]:
        """Persist one signed manifest as prepared; duplicate attempts fail closed."""
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        job = self._uuid(job_id, "job_id")
        worker = self._worker(worker_id)
        if not isinstance(signed_manifest, Mapping) or not isinstance(signed_manifest.get("payload"), Mapping):
            raise ValidationDispatchLedgerError("signed manifest envelope is required")
        document = dict(signed_manifest)
        payload = document["payload"]
        attempt = self._uuid(payload.get("attempt_id"), "manifest attempt_id")
        if payload.get("tenant_id") != tenant or payload.get("job_id") != job:
            raise ValidationDispatchLedgerError("signed manifest tenant/job binding does not match request")
        if payload.get("audience") != worker:
            raise ValidationDispatchLedgerError("signed manifest audience does not match target worker")
        encoded_bytes = canonical_json(document)
        encoded = encoded_bytes.decode("utf-8")
        digest = sha256_hex(encoded_bytes)
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, principal)
                cur.execute(
                    """INSERT INTO omnis.tenant_validation_dispatch
                       (tenant_id, job_id, attempt_id, worker_id, manifest_sha256, signed_manifest)
                       VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                       RETURNING dispatch_id, state, created_at""",
                    (tenant, job, attempt, worker, digest, encoded),
                )
                row = cur.fetchone()
        return {"dispatch_id": str(row["dispatch_id"]), "tenant_id": tenant,
                "job_id": job, "attempt_id": attempt, "worker_id": worker,
                "manifest_sha256": digest,
                "source_tree_sha256": payload.get("source_tree_sha256"),
                "patch_sha256": payload.get("patch_sha256"),
                "state": row["state"], "created_at": row["created_at"]}

    def _transition(self, *, tenant_id: str, principal_id: str, attempt_id: str,
                    expected_state: str, next_state: str, timestamp_column: str,
                    broker_message_id: str | None = None,
                    failure_code: str | None = None) -> dict[str, Any]:
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        attempt = self._uuid(attempt_id, "attempt_id")
        if expected_state not in _STATES or next_state not in _STATES:
            raise ValidationDispatchLedgerError("unknown dispatch state")
        if timestamp_column not in {"publishing_at", "published_at", "started_at", "completed_at"}:
            raise ValidationDispatchLedgerError("invalid dispatch timestamp column")
        if broker_message_id is not None and (
            not isinstance(broker_message_id, str) or not 1 <= len(broker_message_id.strip()) <= 200
        ):
            raise ValidationDispatchLedgerError("broker message ID must contain 1-200 characters")
        if failure_code is not None and (
            not isinstance(failure_code, str) or not 1 <= len(failure_code.strip()) <= 128
        ):
            raise ValidationDispatchLedgerError("failure_code must contain 1-128 characters")
        now = self._now()
        assignments = [f"state = %s", f"{timestamp_column} = %s"]
        params: list[Any] = [next_state, now]
        if broker_message_id is not None:
            assignments.append("broker_message_id = %s")
            params.append(broker_message_id.strip())
        if failure_code is not None:
            assignments.append("failure_code = %s")
            params.append(failure_code.strip())
        params.extend([tenant, attempt, expected_state])
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, principal)
                cur.execute(
                    f"""UPDATE omnis.tenant_validation_dispatch
                        SET {", ".join(assignments)}
                        WHERE tenant_id=%s AND attempt_id=%s AND state=%s
                        RETURNING dispatch_id, tenant_id, job_id, attempt_id, worker_id,
                                  manifest_sha256, state, broker_message_id,
                                  created_at, publishing_at, published_at,
                                  started_at, completed_at, failure_code""",
                    tuple(params),
                )
                row = cur.fetchone()
                if row is None:
                    cur.execute(
                        """SELECT dispatch_id, job_id, attempt_id, worker_id,
                                  manifest_sha256, state, broker_message_id,
                                  created_at, publishing_at, published_at,
                                  started_at, completed_at, failure_code
                           FROM omnis.tenant_validation_dispatch
                           WHERE tenant_id=%s AND attempt_id=%s""",
                        (tenant, attempt),
                    )
                    current = cur.fetchone()
                    if current is None:
                        raise ValidationDispatchLedgerError("dispatch attempt does not exist")
                    raise ValidationDispatchLedgerError(
                        f"dispatch transition conflict: expected {expected_state}, found {current['state']}"
                    )
        return {key: (str(value) if key in {"dispatch_id", "tenant_id", "job_id", "attempt_id"} else value)
                for key, value in row.items()}

    def begin_publish(self, *, tenant_id: str, principal_id: str, attempt_id: str):
        return self._transition(tenant_id=tenant_id, principal_id=principal_id,
            attempt_id=attempt_id, expected_state="prepared", next_state="publishing",
            timestamp_column="publishing_at")

    def mark_published(self, *, tenant_id: str, principal_id: str, attempt_id: str,
                       broker_message_id: str):
        return self._transition(tenant_id=tenant_id, principal_id=principal_id,
            attempt_id=attempt_id, expected_state="publishing", next_state="published",
            timestamp_column="published_at", broker_message_id=broker_message_id)

    def record_artifact_receipts(
        self, *, tenant_id: str, principal_id: str, attempt_id: str,
        receipts: Mapping[str, Mapping[str, Any]],
    ) -> None:
        """Persist the exact two verified upload receipts before publication."""
        import json

        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        attempt = self._uuid(attempt_id, "attempt_id")
        expected = {"snapshot.tar", "patch.diff"}
        if not isinstance(receipts, Mapping) or set(receipts) != expected:
            raise ValidationDispatchLedgerError(
                "exact snapshot.tar and patch.diff receipts are required"
            )
        normalized: list[dict[str, Any]] = []
        for name in sorted(expected):
            receipt = receipts[name]
            if not isinstance(receipt, Mapping) or set(receipt) != {
                "attempt_id", "artifact_name", "sha256", "size_bytes"
            }:
                raise ValidationDispatchLedgerError("artifact receipt shape is invalid")
            size = receipt.get("size_bytes")
            if (
                receipt.get("attempt_id") != attempt
                or receipt.get("artifact_name") != name
                or not isinstance(receipt.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", receipt["sha256"])
                or isinstance(size, bool)
                or not isinstance(size, int)
                or not 1 <= size <= 134217728
            ):
                raise ValidationDispatchLedgerError("artifact receipt identity, digest, or size is invalid")
            normalized.append(dict(receipt))
        encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, principal)
                cur.execute(
                    """SELECT omnis.record_validation_scheduler_artifact_receipts(
                           %s, %s, %s, %s::jsonb)""",
                    (tenant, principal, attempt, encoded),
                )
                row = cur.fetchone()
                result = next(iter(row.values())) if isinstance(row, Mapping) else row[0]
                if result is not True:
                    raise ValidationDispatchLedgerError(
                        "database did not confirm durable artifact receipt recording"
                    )

    def claim_for_worker(self, *, tenant_id: str, principal_id: str, worker_id: str,
                         job_id: str, attempt_id: str, manifest_sha256: str) -> dict[str, Any]:
        """Atomically claim a published attempt for its authenticated worker.

        The caller must derive worker_id from a trusted workload-authentication
        adapter (for example, verified mTLS identity), never from the queue body.
        A failed identity/digest check raises inside the transaction and rolls
        the state transition back. Only one consumer can move published -> running.
        """
        import json
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        job = self._uuid(job_id, "job_id")
        attempt = self._uuid(attempt_id, "attempt_id")
        worker = self._worker(worker_id)
        if not isinstance(manifest_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", manifest_sha256):
            raise ValidationDispatchLedgerError("manifest_sha256 must be lowercase SHA-256 hex")
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, principal)
                cur.execute(
                    """UPDATE omnis.tenant_validation_dispatch
                       SET state='running', started_at=%s
                       WHERE tenant_id=%s AND job_id=%s AND attempt_id=%s
                         AND worker_id=%s AND manifest_sha256=%s AND state='published'
                       RETURNING tenant_id, job_id, attempt_id, worker_id,
                                 manifest_sha256, signed_manifest, state""",
                    (self._now(), tenant, job, attempt, worker, manifest_sha256),
                )
                row = cur.fetchone()
                if row is None:
                    raise ValidationDispatchLedgerError(
                        "dispatch is unavailable, already claimed, or not assigned to this worker"
                    )
                document = row["signed_manifest"]
                if isinstance(document, str):
                    try:
                        document = json.loads(document)
                    except (TypeError, ValueError) as exc:
                        raise ValidationDispatchLedgerError("persisted signed manifest is malformed") from exc
                if not isinstance(document, Mapping) or not isinstance(document.get("payload"), Mapping):
                    raise ValidationDispatchLedgerError("persisted signed manifest is malformed")
                payload = document["payload"]
                digest = sha256_hex(canonical_json(document))
                persisted_identity = (
                    str(row["tenant_id"]) == tenant
                    and str(row["job_id"]) == job
                    and str(row["attempt_id"]) == attempt
                    and row["worker_id"] == worker
                    and str(row["manifest_sha256"]).strip() == manifest_sha256
                    and digest == manifest_sha256
                    and payload.get("tenant_id") == tenant
                    and payload.get("job_id") == job
                    and payload.get("attempt_id") == attempt
                    and payload.get("audience") == worker
                )
                if not persisted_identity:
                    raise ValidationDispatchLedgerError(
                        "persisted dispatch or signed manifest identity/digest mismatch"
                    )
        return {"tenant_id": tenant, "job_id": job, "attempt_id": attempt,
                "worker_id": worker, "manifest_sha256": manifest_sha256,
                "state": "running", "signed_manifest": document}

    def mark_running(self, *, tenant_id: str, principal_id: str, attempt_id: str):
        return self._transition(tenant_id=tenant_id, principal_id=principal_id,
            attempt_id=attempt_id, expected_state="published", next_state="running",
            timestamp_column="started_at")

    def complete(self, *, tenant_id: str, principal_id: str, attempt_id: str,
                 status: str, failure_code: str | None = None):
        if status not in _TERMINAL:
            raise ValidationDispatchLedgerError("completion status is not terminal")
        if status in {"passed", "failed", "blocked"}:
            raise ValidationDispatchLedgerError(
                "validation result states may only be committed by the signed evidence collector"
            )
        if failure_code is None:
            raise ValidationDispatchLedgerError("operational terminal completion requires a failure code")
        return self._transition(tenant_id=tenant_id, principal_id=principal_id,
            attempt_id=attempt_id, expected_state="running", next_state=status,
            timestamp_column="completed_at", failure_code=failure_code)

    def abandon(self, *, tenant_id: str, principal_id: str, attempt_id: str,
                failure_code: str):
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        attempt = self._uuid(attempt_id, "attempt_id")
        if not isinstance(failure_code, str) or not 1 <= len(failure_code.strip()) <= 128:
            raise ValidationDispatchLedgerError("abandonment requires a bounded failure code")
        now = self._now()
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, principal)
                cur.execute(
                    """UPDATE omnis.tenant_validation_dispatch
                       SET state='abandoned', completed_at=%s, failure_code=%s
                       WHERE tenant_id=%s AND attempt_id=%s
                         AND state IN ('prepared','publishing','published','running')
                       RETURNING dispatch_id, job_id, attempt_id, worker_id,
                                 manifest_sha256, state, broker_message_id,
                                 created_at, publishing_at, published_at,
                                 started_at, completed_at, failure_code""",
                    (now, failure_code.strip(), tenant, attempt),
                )
                row = cur.fetchone()
                if row is None:
                    raise ValidationDispatchLedgerError("dispatch cannot be abandoned from its current state")
        return {key: (str(value) if key in {"dispatch_id", "job_id", "attempt_id"} else value)
                for key, value in row.items()}
