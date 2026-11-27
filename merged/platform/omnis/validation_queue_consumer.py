"""Lease-safe orchestration between the durable queue and authenticated workers.

The consumer never executes repository code and never trusts a worker-reported
status. Its injected transport must authenticate the configured worker, deliver
the opaque envelope plus verified attempt artifact, and return only after the
signed result collector confirms a terminal ledger state.
"""
from __future__ import annotations

from threading import Event, Thread
import re
from typing import Any, Mapping, Protocol
from uuid import UUID

from .validation_artifacts import ValidationArtifactError, FilesystemValidationArtifactStore
from .validation_dispatch_publisher import parse_validation_dispatch_message


_TERMINAL_STATES = {
    "passed", "failed", "blocked", "cancelled", "timed_out",
    "infrastructure_error", "abandoned",
}


class ValidationQueueConsumerError(RuntimeError):
    """A durable queue delivery could not be safely completed."""


class ValidationWorkerTransport(Protocol):
    """Operator-configured authenticated transport to one worker identity."""

    worker_id: str

    def execute(
        self, *, queue_message: Mapping[str, str], artifact: Any
    ) -> Mapping[str, Any]:
        """Deliver one attempt and return only after signed result collection."""
        ...


class ValidationQueueConsumer:
    """Process one worker's queue deliveries with lease renewal and fail-closed ack."""

    def __init__(
        self,
        *,
        queue: Any,
        ledger: Any,
        artifact_store: FilesystemValidationArtifactStore,
        transport: ValidationWorkerTransport,
        tenant_id: str,
        principal_id: str,
        consumer_id: str,
        lease_seconds: int = 120,
        renew_interval_seconds: int = 30,
        max_deliveries: int = 3,
        retry_delay_seconds: int = 15,
    ) -> None:
        self.tenant_id = self._uuid(tenant_id, "tenant_id")
        self.principal_id = self._uuid(principal_id, "principal_id")
        if getattr(queue, "tenant_id", None) != self.tenant_id:
            raise ValueError("queue adapter tenant scope does not match consumer tenant")
        if getattr(queue, "principal_id", None) != self.principal_id:
            raise ValueError("queue adapter principal scope does not match consumer principal")
        for name in ("receive", "renew", "release", "acknowledge", "reap_expired_leases"):
            if not callable(getattr(queue, name, None)):
                raise ValueError(f"queue adapter must provide {name}")
        for name in ("get", "complete", "abandon", "reap_stale_prepared"):
            if not callable(getattr(ledger, name, None)):
                raise ValueError(f"dispatch ledger must provide {name}")
        if not callable(getattr(artifact_store, "get", None)) or not callable(
            getattr(artifact_store, "delete", None)
        ):
            raise ValueError("private validation artifact store is required")
        if not callable(getattr(transport, "execute", None)):
            raise ValueError("authenticated worker transport must provide execute")
        worker_id = getattr(transport, "worker_id", None)
        if not isinstance(worker_id, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", worker_id
        ):
            raise ValueError("transport must expose one operator-configured worker identity")
        if not isinstance(consumer_id, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", consumer_id
        ):
            raise ValueError("consumer_id is invalid")
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or not 5 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be between 5 and 300")
        if (
            isinstance(renew_interval_seconds, bool)
            or not isinstance(renew_interval_seconds, int)
            or not 1 <= renew_interval_seconds < lease_seconds
        ):
            raise ValueError("renew interval must be positive and shorter than the lease")
        if isinstance(max_deliveries, bool) or not isinstance(max_deliveries, int) or not 1 <= max_deliveries <= 20:
            raise ValueError("max_deliveries must be between 1 and 20")
        if isinstance(retry_delay_seconds, bool) or not isinstance(retry_delay_seconds, int) or not 1 <= retry_delay_seconds <= 300:
            raise ValueError("retry_delay_seconds must be between 1 and 300")
        self.queue = queue
        self.ledger = ledger
        self.artifact_store = artifact_store
        self.transport = transport
        self.worker_id = worker_id
        self.consumer_id = consumer_id
        self.lease_seconds = lease_seconds
        self.renew_interval_seconds = renew_interval_seconds
        self.max_deliveries = max_deliveries
        self.retry_delay_seconds = retry_delay_seconds

    @staticmethod
    def _uuid(value: str, field: str) -> str:
        if not isinstance(value, str):
            raise ValueError(f"{field} must be a canonical UUID")
        try:
            normalized = str(UUID(value))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError(f"{field} must be a canonical UUID") from exc
        if normalized != value:
            raise ValueError(f"{field} must be a canonical UUID")
        return normalized

    def _renew_lease(
        self, *, queue_id: str, lease_token: str, stop: Event, errors: list[Exception]
    ) -> None:
        while not stop.wait(self.renew_interval_seconds):
            try:
                self.queue.renew(
                    queue_id=queue_id,
                    lease_token=lease_token,
                    consumer_id=self.consumer_id,
                    lease_seconds=self.lease_seconds,
                )
            except Exception as exc:
                errors.append(exc)
                return

    def _acknowledge_terminal(self, *, queue_id: str, lease_token: str, attempt_id: str) -> bool:
        try:
            self.queue.acknowledge(
                queue_id=queue_id,
                lease_token=lease_token,
                consumer_id=self.consumer_id,
            )
        except Exception:
            # Expired leases on terminal dispatches are acknowledged by the
            # queue's atomic reaper. The terminal ledger state remains authority.
            return False
        self.artifact_store.delete(attempt_id)
        return True

    def _finish_transport_failure(
        self, *, message: Mapping[str, str], delivery: Mapping[str, Any],
        state: str, failure_code: str,
    ) -> dict[str, Any]:
        attempt = message["attempt_id"]
        queue_id = str(delivery["queue_id"])
        token = str(delivery["lease_token"])
        count = int(delivery["delivery_count"])
        if state == "published":
            if count < self.max_deliveries:
                try:
                    self.queue.release(
                        queue_id=queue_id,
                        lease_token=token,
                        consumer_id=self.consumer_id,
                        delay_seconds=min(300, self.retry_delay_seconds * count),
                    )
                    return {"attempt_id": attempt, "state": "retry_scheduled", "delivery_count": count}
                except Exception:
                    return {"attempt_id": attempt, "state": "lease_expired_retry_pending", "delivery_count": count}
            self.ledger.abandon(
                tenant_id=self.tenant_id,
                principal_id=self.principal_id,
                attempt_id=attempt,
                failure_code=failure_code or "worker_delivery_exhausted",
            )
        elif state == "running":
            self.ledger.complete(
                tenant_id=self.tenant_id,
                principal_id=self.principal_id,
                attempt_id=attempt,
                status="infrastructure_error",
                failure_code=failure_code,
            )
        elif state not in _TERMINAL_STATES:
            raise ValidationQueueConsumerError("dispatch entered an unsupported lifecycle state")
        acknowledged = self._acknowledge_terminal(
            queue_id=queue_id, lease_token=token, attempt_id=attempt
        )
        if state == "published" and count >= self.max_deliveries:
            final_state = "abandoned"
        elif state == "running":
            final_state = "infrastructure_error"
        else:
            final_state = state
        return {
            "attempt_id": attempt,
            "state": final_state,
            "acknowledged": acknowledged,
            "delivery_count": count,
        }

    def _process_delivery(self, delivery: Mapping[str, Any]) -> dict[str, Any]:
        try:
            parsed = parse_validation_dispatch_message(delivery["message"])
        except Exception as exc:
            raise ValidationQueueConsumerError("persisted queue envelope is malformed") from exc
        message = parsed.to_dict()
        if parsed.tenant_id != self.tenant_id or parsed.worker_id != self.worker_id:
            raise ValidationQueueConsumerError("queue delivery scope does not match this consumer")
        attempt = parsed.attempt_id
        queue_id = str(delivery["queue_id"])
        lease_token = str(delivery["lease_token"])

        try:
            artifact = self.artifact_store.get(attempt)
        except ValidationArtifactError:
            dispatch = self.ledger.get(
                tenant_id=self.tenant_id, principal_id=self.principal_id, attempt_id=attempt
            )
            return self._finish_transport_failure(
                message=message, delivery=delivery, state=dispatch["state"],
                failure_code="validation_artifact_unavailable",
            )

        stop = Event()
        renewal_errors: list[Exception] = []
        renewer = Thread(
            target=self._renew_lease,
            kwargs={
                "queue_id": queue_id,
                "lease_token": lease_token,
                "stop": stop,
                "errors": renewal_errors,
            },
            daemon=True,
            name=f"omnis-lease-{attempt[:8]}",
        )
        renewer.start()
        transport_error: Exception | None = None
        receipt: Mapping[str, Any] | None = None
        try:
            receipt = self.transport.execute(queue_message=message, artifact=artifact)
            if not isinstance(receipt, Mapping):
                raise ValidationQueueConsumerError("worker transport returned a malformed receipt")
        except Exception as exc:
            transport_error = exc
        finally:
            stop.set()
            renewer.join(timeout=max(1, self.renew_interval_seconds + 1))

        dispatch = self.ledger.get(
            tenant_id=self.tenant_id, principal_id=self.principal_id, attempt_id=attempt
        )
        state = dispatch["state"]
        if state in _TERMINAL_STATES:
            acknowledged = self._acknowledge_terminal(
                queue_id=queue_id, lease_token=lease_token, attempt_id=attempt
            )
            return {
                "attempt_id": attempt,
                "state": state,
                "acknowledged": acknowledged,
                "receipt": dict(receipt) if receipt is not None else None,
                "transport_error": type(transport_error).__name__ if transport_error else None,
                "lease_renewal_failed": bool(renewal_errors),
            }
        if transport_error is not None:
            return self._finish_transport_failure(
                message=message, delivery=delivery, state=state,
                failure_code="worker_transport_failed",
            )
        # A transport receipt is not proof of result collection. If the ledger
        # remains live, fail closed rather than acknowledging a claimed attempt.
        return self._finish_transport_failure(
            message=message, delivery=delivery, state=state,
            failure_code="worker_result_not_collected",
        )

    def process_once(self) -> list[dict[str, Any]]:
        """Reap expired deliveries, then process at most one newly leased message."""
        stale = self.ledger.reap_stale_prepared(
            tenant_id=self.tenant_id,
            principal_id=self.principal_id,
            older_than_seconds=300,
            limit=50,
        )
        for item in stale:
            self.artifact_store.delete(item["attempt_id"])
        reaped = self.queue.reap_expired_leases(limit=50)
        for item in reaped:
            self.artifact_store.delete(item["attempt_id"])
        deliveries = self.queue.receive(
            worker_id=self.worker_id,
            consumer_id=self.consumer_id,
            limit=1,
            lease_seconds=self.lease_seconds,
        )
        return [self._process_delivery(delivery) for delivery in deliveries]

    def run_forever(self, stop_event: Event, *, idle_sleep_seconds: float = 1.0) -> None:
        """Run this single-worker consumer until the operator stops the process."""
        if not isinstance(stop_event, Event):
            raise ValueError("stop_event must be a threading.Event")
        if not isinstance(idle_sleep_seconds, (int, float)) or not 0.1 <= idle_sleep_seconds <= 30:
            raise ValueError("idle_sleep_seconds must be between 0.1 and 30 seconds")
        while not stop_event.is_set():
            outcomes = self.process_once()
            if not outcomes:
                stop_event.wait(idle_sleep_seconds)
