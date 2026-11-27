"""Tenant-scoped PostgreSQL durable queue for opaque validation dispatches.

Delivery is at-least-once and lease-based. A queue delivery is not authority
to execute: the worker must authenticate and atomically claim the matching
published dispatch through ValidationDispatchClaimService.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping
from uuid import UUID

from .validation_dispatch_publisher import parse_validation_dispatch_message


class ValidationQueueError(ValueError):
    """A durable validation queue operation is invalid or unavailable."""


class PostgresValidationQueue:
    """PostgreSQL queue adapter implementing the ValidationQueue publish contract."""

    def __init__(
        self,
        dsn: str,
        *,
        tenant_id: str,
        principal_id: str,
        connect_factory: Callable[[], Any] | None = None,
    ) -> None:
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValidationQueueError("queue PostgreSQL DSN is required")
        self.tenant_id = self._uuid(tenant_id, "tenant_id")
        self.principal_id = self._uuid(principal_id, "principal_id")
        self.dsn = dsn
        self._connect_factory = connect_factory

    @staticmethod
    def _uuid(value: str, field: str) -> str:
        if not isinstance(value, str):
            raise ValidationQueueError(f"{field} must be a canonical UUID")
        try:
            normalized = str(UUID(value))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValidationQueueError(f"{field} must be a canonical UUID") from exc
        if normalized != value:
            raise ValidationQueueError(f"{field} must be a canonical UUID")
        return normalized

    @staticmethod
    def _worker(value: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value):
            raise ValidationQueueError("worker_id is invalid")
        return value

    @staticmethod
    def _consumer(value: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value):
            raise ValidationQueueError("consumer_id is invalid")
        return value

    def _connect(self):
        if self._connect_factory is not None:
            return self._connect_factory()
        try:
            from psycopg.rows import dict_row
            from .postgres_connection import connect_postgres
            return connect_postgres(self.dsn, dict_row, statement_timeout_ms=5000)
        except Exception as exc:
            raise RuntimeError("validation queue database is unavailable") from exc

    def _scope(self, cur) -> None:
        cur.execute("SELECT set_config('omnis.tenant_id', %s, true)", (self.tenant_id,))
        cur.execute("SELECT set_config('omnis.principal_id', %s, true)", (self.principal_id,))

    def publish(self, message: Mapping[str, str], *, idempotency_key: str) -> str:
        """Durably enqueue one opaque message and return its stable queue UUID."""
        parsed = parse_validation_dispatch_message(message)
        attempt = self._uuid(idempotency_key, "idempotency_key")
        if parsed.attempt_id != attempt:
            raise ValidationQueueError("idempotency key must equal dispatch attempt_id")
        if parsed.tenant_id != self.tenant_id:
            raise ValidationQueueError("dispatch tenant does not match queue tenant")
        document = parsed.to_dict()
        encoded = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur)
                cur.execute(
                    """INSERT INTO omnis.tenant_validation_dispatch_queue
                       (tenant_id, attempt_id, job_id, worker_id, manifest_sha256, message_json)
                       VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                       ON CONFLICT (tenant_id, attempt_id) DO NOTHING
                       RETURNING queue_id""",
                    (self.tenant_id, attempt, parsed.job_id, parsed.worker_id, parsed.manifest_sha256, encoded),
                )
                row = cur.fetchone()
                if row is not None:
                    return str(row["queue_id"])
                cur.execute(
                    """SELECT queue_id, message_json, acked_at
                       FROM omnis.tenant_validation_dispatch_queue
                       WHERE tenant_id=%s AND attempt_id=%s""",
                    (self.tenant_id, attempt),
                )
                existing = cur.fetchone()
                if existing is None:
                    raise ValidationQueueError("queue insert conflict could not be reconciled")
                existing_message = existing["message_json"]
                if isinstance(existing_message, str):
                    existing_message = json.loads(existing_message)
                if existing_message != document:
                    raise ValidationQueueError("idempotency key is already bound to another dispatch")
                if existing["acked_at"] is not None:
                    raise ValidationQueueError("dispatch queue message has already been acknowledged")
                return str(existing["queue_id"])

    def receive(
        self,
        *,
        worker_id: str,
        consumer_id: str,
        limit: int = 1,
        lease_seconds: int = 60,
    ) -> list[dict[str, Any]]:
        """Lease published messages for one worker; expired leases are redelivered."""
        worker = self._worker(worker_id)
        consumer = self._consumer(consumer_id)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValidationQueueError("receive limit must be between 1 and 50")
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or not 5 <= lease_seconds <= 300:
            raise ValidationQueueError("lease_seconds must be between 5 and 300")
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur)
                cur.execute(
                    """WITH candidates AS (
                         SELECT q.queue_id
                         FROM omnis.tenant_validation_dispatch_queue q
                         JOIN omnis.tenant_validation_dispatch d
                           ON d.tenant_id=q.tenant_id AND d.attempt_id=q.attempt_id AND d.job_id=q.job_id
                         WHERE q.tenant_id=%s AND q.worker_id=%s AND q.acked_at IS NULL
                           AND q.available_at <= now()
                           AND (q.lease_expires_at IS NULL OR q.lease_expires_at <= now())
                           AND d.state='published'
                           AND d.worker_id=q.worker_id
                           AND d.manifest_sha256=q.manifest_sha256
                         ORDER BY q.created_at, q.queue_id
                         LIMIT %s
                         FOR UPDATE OF q SKIP LOCKED
                       )
                       UPDATE omnis.tenant_validation_dispatch_queue q
                       SET lease_owner=%s, lease_token=gen_random_uuid(),
                           lease_expires_at=now() + (%s * interval '1 second'),
                           delivery_count=q.delivery_count + 1
                       FROM candidates c
                       WHERE q.queue_id=c.queue_id
                       RETURNING q.queue_id, q.message_json, q.lease_token,
                                 q.lease_expires_at, q.delivery_count""",
                    (self.tenant_id, worker, limit, consumer, lease_seconds),
                )
                rows = cur.fetchall()
        result = []
        for row in rows:
            message = row["message_json"]
            if isinstance(message, str):
                message = json.loads(message)
            parsed = parse_validation_dispatch_message(message)
            if parsed.tenant_id != self.tenant_id or parsed.worker_id != worker:
                raise ValidationQueueError("persisted queue message scope mismatch")
            result.append({
                "queue_id": str(row["queue_id"]),
                "message": parsed.to_dict(),
                "lease_token": str(row["lease_token"]),
                "lease_expires_at": row["lease_expires_at"],
                "delivery_count": row["delivery_count"],
            })
        return result

    def renew(
        self, *, queue_id: str, lease_token: str, consumer_id: str,
        lease_seconds: int = 60,
    ) -> Any:
        """Extend only a live lease held by this consumer and exact token."""
        queue = self._uuid(queue_id, "queue_id")
        token = self._uuid(lease_token, "lease_token")
        consumer = self._consumer(consumer_id)
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or not 5 <= lease_seconds <= 300:
            raise ValidationQueueError("lease_seconds must be between 5 and 300")
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur)
                cur.execute(
                    """UPDATE omnis.tenant_validation_dispatch_queue q
                       SET lease_expires_at=now() + (%s * interval '1 second')
                       FROM omnis.tenant_validation_dispatch d
                       WHERE q.tenant_id=%s AND q.queue_id=%s AND q.lease_owner=%s
                         AND q.lease_token=%s AND q.acked_at IS NULL
                         AND q.lease_expires_at > now()
                         AND d.tenant_id=q.tenant_id AND d.attempt_id=q.attempt_id
                         AND d.state IN ('published','running')
                       RETURNING q.lease_expires_at""",
                    (lease_seconds, self.tenant_id, queue, consumer, token),
                )
                row = cur.fetchone()
                if row is None:
                    raise ValidationQueueError("queue lease is stale, expired, foreign, or already acknowledged")
                return row["lease_expires_at"]

    def reap_expired_leases(self, *, limit: int = 50) -> list[dict[str, str]]:
        """Fail closed on expired claimed work, then acknowledge atomically.

        Queue and dispatch rows are locked in one statement. A still-running
        attempt with an expired lease is terminalized in a second statement;
        terminal rows with either expired or no lease are acknowledged in a
        third statement in the same transaction. This also clears queue rows
        left behind when a scheduler crashed during publication. Keeping
        these as ordered statements lets the database acknowledgement trigger
        observe the terminal dispatch state. A retry requires a fresh attempt.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValidationQueueError("reap limit must be between 1 and 500")
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur)
                cur.execute(
                    """SELECT q.queue_id, q.attempt_id, d.state
                       FROM omnis.tenant_validation_dispatch_queue q
                       JOIN omnis.tenant_validation_dispatch d
                         ON d.tenant_id=q.tenant_id AND d.attempt_id=q.attempt_id
                       WHERE q.tenant_id=%s AND q.acked_at IS NULL
                         AND (
                           (q.lease_token IS NOT NULL AND q.lease_expires_at <= now()
                            AND (d.state='running' OR d.state IN
                              ('passed','failed','blocked','cancelled','timed_out',
                               'infrastructure_error','abandoned')))
                           OR (q.lease_token IS NULL AND d.state IN
                              ('passed','failed','blocked','cancelled','timed_out',
                               'infrastructure_error','abandoned'))
                         )
                       ORDER BY q.lease_expires_at, q.queue_id
                       LIMIT %s
                       FOR UPDATE OF q, d SKIP LOCKED""",
                    (self.tenant_id, limit),
                )
                candidates = cur.fetchall()
                if not candidates:
                    return []

                running_attempts = [
                    UUID(str(row["attempt_id"])) for row in candidates if row["state"] == "running"
                ]
                if running_attempts:
                    cur.execute(
                        """UPDATE omnis.tenant_validation_dispatch
                           SET state='infrastructure_error', completed_at=now(),
                               failure_code='worker_lease_expired'
                           WHERE tenant_id=%s AND attempt_id=ANY(%s::uuid[])
                             AND state='running'""",
                        (self.tenant_id, running_attempts),
                    )

                queue_ids = [UUID(str(row["queue_id"])) for row in candidates]
                cur.execute(
                    """UPDATE omnis.tenant_validation_dispatch_queue q
                       SET acked_at=now(), lease_owner=NULL, lease_token=NULL,
                           lease_expires_at=NULL
                       FROM omnis.tenant_validation_dispatch d
                       WHERE q.tenant_id=%s AND q.queue_id=ANY(%s::uuid[])
                         AND q.acked_at IS NULL
                         AND (q.lease_token IS NULL OR q.lease_expires_at <= now())
                         AND d.tenant_id=q.tenant_id AND d.attempt_id=q.attempt_id
                         AND d.state IN ('passed','failed','blocked','cancelled','timed_out',
                                         'infrastructure_error','abandoned')
                       RETURNING q.queue_id, q.attempt_id""",
                    (self.tenant_id, queue_ids),
                )
                rows = cur.fetchall()
        return [
            {"queue_id": str(row["queue_id"]), "attempt_id": str(row["attempt_id"])}
            for row in rows
        ]

    def acknowledge(
        self, *, queue_id: str, lease_token: str, consumer_id: str
    ) -> None:
        """Acknowledge only the current lease holder's exact delivery token."""
        queue = self._uuid(queue_id, "queue_id")
        token = self._uuid(lease_token, "lease_token")
        consumer = self._consumer(consumer_id)
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur)
                cur.execute(
                    """UPDATE omnis.tenant_validation_dispatch_queue q
                       SET acked_at=now(), lease_owner=NULL, lease_token=NULL,
                           lease_expires_at=NULL
                       FROM omnis.tenant_validation_dispatch d
                       WHERE q.tenant_id=%s AND q.queue_id=%s AND q.lease_owner=%s
                         AND q.lease_token=%s AND q.acked_at IS NULL
                         AND q.lease_expires_at > now()
                         AND d.tenant_id=q.tenant_id AND d.attempt_id=q.attempt_id
                         AND d.state IN ('passed','failed','blocked','cancelled','timed_out',
                                         'infrastructure_error','abandoned')
                       RETURNING q.queue_id""",
                    (self.tenant_id, queue, consumer, token),
                )
                if cur.fetchone() is None:
                    raise ValidationQueueError("queue lease is stale, foreign, or already acknowledged")

    def release(
        self, *, queue_id: str, lease_token: str, consumer_id: str, delay_seconds: int = 0
    ) -> None:
        """Release a delivery for retry without changing its immutable message."""
        queue = self._uuid(queue_id, "queue_id")
        token = self._uuid(lease_token, "lease_token")
        consumer = self._consumer(consumer_id)
        if isinstance(delay_seconds, bool) or not isinstance(delay_seconds, int) or not 0 <= delay_seconds <= 300:
            raise ValidationQueueError("delay_seconds must be between 0 and 300")
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur)
                cur.execute(
                    """UPDATE omnis.tenant_validation_dispatch_queue q
                       SET available_at=now() + (%s * interval '1 second'),
                           lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL
                       FROM omnis.tenant_validation_dispatch d
                       WHERE q.tenant_id=%s AND q.queue_id=%s AND q.lease_owner=%s
                         AND q.lease_token=%s AND q.acked_at IS NULL
                         AND q.lease_expires_at > now()
                         AND d.tenant_id=q.tenant_id AND d.attempt_id=q.attempt_id
                         AND d.state='published'
                       RETURNING q.queue_id""",
                    (delay_seconds, self.tenant_id, queue, consumer, token),
                )
                if cur.fetchone() is None:
                    raise ValidationQueueError("queue lease is stale, foreign, or already acknowledged")
