"""Lease-safe OMNIS validation queue consumer.

This process is deliberately separate from the API and scheduler. It receives
only opaque queue metadata, claims through an authenticated HTTPS transport,
loads attempt-bound content from the private artifact store, delegates policy
verification and execution to SignedValidationWorker, and acknowledges only
after the result collector confirms durable acceptance.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .validation_dispatch_publisher import parse_validation_dispatch_message


class ValidationConsumerError(RuntimeError):
    """The queue consumer cannot safely process a dispatch."""


class DefinitiveClaimRejected(ValidationConsumerError):
    """The control plane definitively rejected a claim before it was accepted."""


class WorkerTransportUncertain(ValidationConsumerError):
    """The transport outcome is ambiguous; the queue lease must not be released."""


@dataclass(frozen=True, slots=True)
class ConsumerOutcome:
    attempt_id: str
    state: str
    detail: str


class _DeliveryCancellation:
    """Expose operator shutdown and lease loss as one runner cancellation signal."""

    def __init__(
        self,
        operator_cancel: threading.Event | None,
        lease_lost: threading.Event,
    ) -> None:
        self._operator_cancel = operator_cancel
        self._lease_lost = lease_lost

    def is_set(self) -> bool:
        return self._lease_lost.is_set() or (
            self._operator_cancel is not None and self._operator_cancel.is_set()
        )


class ValidationQueueConsumer:
    """Process queue deliveries without unsafe retries after an ambiguous claim.

    claim_transport(message, bearer_token) returns the authenticated claim
    response. result_transport(envelope, bearer_token) returns only after the
    collector has committed the signed result. Credential callbacks mint
    short-lived, attempt-bound credentials with the appropriate audience.
    """

    def __init__(
        self,
        *,
        queue: Any,
        artifact_store: Any,
        signed_worker: Any,
        worker_id: str,
        consumer_id: str,
        policy_resolver: Callable[[str], Any],
        claim_transport: Callable[[Mapping[str, str], str], Mapping[str, Any]],
        result_transport: Callable[[Mapping[str, Any], str], Any],
        claim_credential: Callable[[str], str],
        result_credential: Callable[[str], str],
        lease_seconds: int = 60,
        renewal_interval_seconds: int = 15,
        release_delay_seconds: int = 30,
    ) -> None:
        if not 5 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be between 5 and 300")
        if not 1 <= renewal_interval_seconds < lease_seconds:
            raise ValueError("renewal interval must be positive and shorter than the lease")
        if not 0 <= release_delay_seconds <= 300:
            raise ValueError("release delay must be between 0 and 300")
        if not callable(getattr(queue, "receive", None)) or not callable(getattr(queue, "renew", None)):
            raise ValueError("queue adapter must support receive and renew")
        if not callable(getattr(queue, "acknowledge", None)) or not callable(getattr(queue, "release", None)):
            raise ValueError("queue adapter must support acknowledge and release")
        if not callable(getattr(artifact_store, "get", None)):
            raise ValueError("private attempt artifact store is required")
        if not callable(getattr(signed_worker, "execute", None)):
            raise ValueError("signed validation worker is required")
        for name, value in {
            "policy_resolver": policy_resolver,
            "claim_transport": claim_transport,
            "result_transport": result_transport,
            "claim_credential": claim_credential,
            "result_credential": result_credential,
        }.items():
            if not callable(value):
                raise ValueError(f"{name} must be callable")
        self.queue = queue
        self.artifact_store = artifact_store
        self.signed_worker = signed_worker
        self.worker_id = worker_id
        self.consumer_id = consumer_id
        self.policy_resolver = policy_resolver
        self.claim_transport = claim_transport
        self.result_transport = result_transport
        self.claim_credential = claim_credential
        self.result_credential = result_credential
        self.lease_seconds = lease_seconds
        self.renewal_interval_seconds = renewal_interval_seconds
        self.release_delay_seconds = release_delay_seconds
        self._health_lock = threading.Lock()
        self._health = {
            "started_at": time.time(),
            "last_poll_at": None,
            "last_success_at": None,
            "last_error_at": None,
            "consecutive_errors": 0,
            "processed": 0,
            "acknowledged": 0,
            "uncertain": 0,
            "failed": 0,
        }

    def health_snapshot(self) -> dict[str, Any]:
        """Return bounded process-health counters without exposing secrets or payloads."""
        with self._health_lock:
            snapshot = dict(self._health)
        snapshot["schema"] = "omnis.validation-consumer-health.v1"
        snapshot["live"] = True
        snapshot["ready"] = (
            snapshot["last_poll_at"] is not None
            and snapshot["consecutive_errors"] < 5
        )
        return snapshot

    def _record_error(self) -> None:
        with self._health_lock:
            self._health["last_error_at"] = time.time()
            self._health["consecutive_errors"] += 1

    def _renew_until_stopped(self, delivery: Mapping[str, Any], stop: threading.Event,
                             lease_lost: threading.Event) -> None:
        while not stop.wait(self.renewal_interval_seconds):
            try:
                self.queue.renew(
                    queue_id=delivery["queue_id"],
                    lease_token=delivery["lease_token"],
                    consumer_id=self.consumer_id,
                    lease_seconds=self.lease_seconds,
                )
            except Exception:
                # A lost/uncertain lease is terminal for this local execution.
                # Never submit a result or acknowledge after losing ownership.
                lease_lost.set()
                return

    @staticmethod
    def _validate_claim_response(
        response: Mapping[str, Any], message: Mapping[str, str]
    ) -> Mapping[str, Any]:
        if not isinstance(response, Mapping):
            raise ValidationConsumerError("claim response is not an object")
        expected = {
            "tenant_id": message["tenant_id"],
            "job_id": message["job_id"],
            "attempt_id": message["attempt_id"],
            "worker_id": message["worker_id"],
            "manifest_sha256": message["manifest_sha256"],
        }
        for key, value in expected.items():
            if response.get(key) != value:
                raise ValidationConsumerError("claim response identity does not match queue delivery")
        manifest = response.get("signed_manifest")
        if not isinstance(manifest, Mapping) or not isinstance(manifest.get("payload"), Mapping):
            raise ValidationConsumerError("claim response has no signed manifest")
        payload = manifest["payload"]
        if payload.get("attempt_id") != message["attempt_id"]:
            raise ValidationConsumerError("signed manifest attempt does not match queue delivery")
        if payload.get("tenant_id") != message["tenant_id"] or payload.get("job_id") != message["job_id"]:
            raise ValidationConsumerError("signed manifest tenant/job binding does not match queue delivery")
        if payload.get("audience") != message["worker_id"]:
            raise ValidationConsumerError("signed manifest audience does not match worker identity")
        return manifest

    @staticmethod
    def _validate_result_receipt(
        receipt: Any, message: Mapping[str, str], *, expected_status: str
    ) -> Mapping[str, Any]:
        """Require the collector's durable, attempt-bound acknowledgement receipt."""
        from uuid import UUID

        if not isinstance(receipt, Mapping):
            raise ValidationConsumerError("collector receipt is not an object")
        required = {
            "validation_id", "tenant_id", "job_id", "attempt_id",
            "status", "idempotent_replay",
        }
        if set(receipt) != required:
            raise ValidationConsumerError("collector receipt fields are invalid")
        for field in ("tenant_id", "job_id", "attempt_id"):
            if receipt.get(field) != message[field]:
                raise ValidationConsumerError("collector receipt identity does not match queue delivery")
        try:
            if str(UUID(str(receipt["validation_id"]))) != receipt["validation_id"]:
                raise ValueError("non-canonical UUID")
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValidationConsumerError("collector receipt validation_id is invalid") from exc
        if receipt.get("status") not in {"passed", "failed", "blocked"}:
            raise ValidationConsumerError("collector receipt is not terminal")
        if expected_status not in {"passed", "failed", "blocked"} or receipt.get("status") != expected_status:
            raise ValidationConsumerError("collector receipt status does not match the signed worker result")
        if not isinstance(receipt.get("idempotent_replay"), bool):
            raise ValidationConsumerError("collector receipt replay marker is invalid")
        return receipt

    def process_delivery(
        self, delivery: Mapping[str, Any], *, cancel_event: threading.Event | None = None
    ) -> ConsumerOutcome:
        """Process one leased delivery; ambiguous network outcomes are never released."""
        if not isinstance(delivery, Mapping):
            raise ValidationConsumerError("queue delivery must be an object")
        if cancel_event is not None and cancel_event.is_set():
            self.queue.release(
                queue_id=delivery["queue_id"],
                lease_token=delivery["lease_token"],
                consumer_id=self.consumer_id,
                delay_seconds=self.release_delay_seconds,
            )
            return ConsumerOutcome(
                str(delivery.get("message", {}).get("attempt_id", "unknown")),
                "cancelled_before_claim",
                "shutdown requested before authenticated claim",
            )
        message = parse_validation_dispatch_message(delivery.get("message")).to_dict()
        attempt_id = message["attempt_id"]
        if message["worker_id"] != self.worker_id:
            # The queue adapter should filter this, but reject a misrouted row.
            self.queue.release(
                queue_id=delivery["queue_id"],
                lease_token=delivery["lease_token"],
                consumer_id=self.consumer_id,
                delay_seconds=self.release_delay_seconds,
            )
            return ConsumerOutcome(attempt_id, "released", "worker audience mismatch")

        stop = threading.Event()
        lease_lost = threading.Event()
        renewer = threading.Thread(
            target=self._renew_until_stopped,
            args=(delivery, stop, lease_lost),
            name=f"omnis-lease-{attempt_id[:8]}",
            daemon=True,
        )
        renewer.start()
        claimed = False
        acknowledged = False
        try:
            claim_token = self.claim_credential(attempt_id)
            # Credential minting may block while the lease-renewal thread runs.
            # Re-check ownership before making the state-changing claim request.
            if lease_lost.is_set():
                return ConsumerOutcome(attempt_id, "lease_lost", "lease renewal failed before claim")
            if cancel_event is not None and cancel_event.is_set():
                return ConsumerOutcome(attempt_id, "cancelled", "operator shutdown before claim")
            try:
                claim = self.claim_transport(message, claim_token)
            except DefinitiveClaimRejected:
                self.queue.release(
                    queue_id=delivery["queue_id"],
                    lease_token=delivery["lease_token"],
                    consumer_id=self.consumer_id,
                    delay_seconds=self.release_delay_seconds,
                )
                return ConsumerOutcome(attempt_id, "released", "claim was definitively rejected")
            except Exception:
                # The server may have committed published -> running before the
                # response was lost. Keep the lease for expiry/reaper recovery.
                return ConsumerOutcome(attempt_id, "uncertain", "claim outcome is unknown; lease retained")

            claimed = True
            manifest = self._validate_claim_response(claim, message)
            if lease_lost.is_set():
                return ConsumerOutcome(attempt_id, "lease_lost", "lease renewal failed during claim")
            if cancel_event is not None and cancel_event.is_set():
                return ConsumerOutcome(attempt_id, "cancelled", "operator shutdown during claim")
            payload = manifest["payload"]
            artifact = self.artifact_store.get(
                attempt_id,
                expected_source_tree_sha256=payload.get("source_tree_sha256"),
                expected_patch_sha256=payload.get("patch_sha256"),
            )
            if artifact.source_tree_sha256 != payload.get("source_tree_sha256"):
                raise ValidationConsumerError("staged source snapshot digest differs from signed manifest")
            if artifact.patch_sha256 != payload.get("patch_sha256"):
                raise ValidationConsumerError("staged patch digest differs from signed manifest")
            policy = self.policy_resolver(payload.get("profile_id"))
            execute_arguments = {
                "manifest_document": dict(manifest),
                "repository_snapshot": str(artifact.snapshot_path),
                "patch": artifact.patch,
                "policy": policy,
            }
            # Lease renewal failure is equivalent to cancellation: the local
            # worker must stop the active container, not merely suppress its result
            # after execution eventually returns.
            combined_cancel = _DeliveryCancellation(cancel_event, lease_lost)
            execute_arguments["cancel_event"] = combined_cancel
            if combined_cancel.is_set():
                state = "lease_lost" if lease_lost.is_set() else "cancelled"
                detail = (
                    "lease renewal failed before validation"
                    if lease_lost.is_set()
                    else "operator shutdown before validation"
                )
                return ConsumerOutcome(attempt_id, state, detail)
            signed_result = self.signed_worker.execute(**execute_arguments)
            if lease_lost.is_set():
                return ConsumerOutcome(attempt_id, "lease_lost", "lease renewal failed during validation")
            if cancel_event is not None and cancel_event.is_set():
                return ConsumerOutcome(attempt_id, "cancelled", "operator shutdown cancelled validation")
            result_payload = signed_result.get("payload") if isinstance(signed_result, Mapping) else None
            if (
                not isinstance(result_payload, Mapping)
                or result_payload.get("attempt_id") != attempt_id
                or result_payload.get("status") not in {"passed", "failed", "blocked"}
            ):
                raise ValidationConsumerError("signed worker result identity or terminal status is invalid")
            if lease_lost.is_set():
                return ConsumerOutcome(attempt_id, "lease_lost", "lease renewal failed before result submission")

            result_envelope = {
                "schema": "omnis-validation-result-submission-v1",
                "tenant_id": message["tenant_id"],
                "job_id": message["job_id"],
                "manifest_document": dict(manifest),
                "result_document": signed_result,
            }
            result_token = self.result_credential(attempt_id)
            try:
                accepted = self.result_transport(result_envelope, result_token)
            except Exception:
                # The collector may have committed before the response failed.
                # Never rerun or acknowledge here; the reaper reconciles terminal
                # dispatch state and the collector accepts an identical retry.
                return ConsumerOutcome(attempt_id, "result_uncertain", "result submission outcome is unknown")
            try:
                self._validate_result_receipt(
                    accepted, message, expected_status=result_payload["status"]
                )
            except ValidationConsumerError:
                return ConsumerOutcome(
                    attempt_id, "result_rejected",
                    "collector receipt is missing, malformed, or not bound to this attempt",
                )
            if lease_lost.is_set():
                return ConsumerOutcome(attempt_id, "lease_lost", "lease expired before acknowledgement")
            if cancel_event is not None and cancel_event.is_set():
                return ConsumerOutcome(attempt_id, "cancelled", "operator shutdown before acknowledgement")

            self.queue.acknowledge(
                queue_id=delivery["queue_id"],
                lease_token=delivery["lease_token"],
                consumer_id=self.consumer_id,
            )
            acknowledged = True
            try:
                self.artifact_store.delete(attempt_id)
            except Exception:
                # Evidence is already durable. Retention cleanup is retried by
                # the operator cleanup task; it must not undo acknowledgement.
                pass
            return ConsumerOutcome(attempt_id, "acknowledged", "signed result accepted and queue lease acknowledged")
        except Exception as exc:
            if not claimed and not isinstance(exc, WorkerTransportUncertain):
                # Local pre-claim failures are safe to release. Once claim has
                # returned, all failures are recovered through lease expiry.
                try:
                    self.queue.release(
                        queue_id=delivery["queue_id"],
                        lease_token=delivery["lease_token"],
                        consumer_id=self.consumer_id,
                        delay_seconds=self.release_delay_seconds,
                    )
                    return ConsumerOutcome(attempt_id, "released", "pre-claim processing failed")
                except Exception:
                    pass
            return ConsumerOutcome(
                attempt_id,
                "failed_after_claim" if claimed else "uncertain",
                "delivery retained for lease-expiry reconciliation",
            )
        finally:
            stop.set()
            renewer.join(timeout=self.renewal_interval_seconds + 1)
            if acknowledged:
                # Do not leave a renewal thread running after terminal ack.
                lease_lost.set()

    def run_once(
        self, *, limit: int = 1, cancel_event: threading.Event | None = None
    ) -> list[ConsumerOutcome]:
        """Receive and process a bounded batch of queue messages."""
        try:
            deliveries = self.queue.receive(
                worker_id=self.worker_id,
                consumer_id=self.consumer_id,
                limit=limit,
                lease_seconds=self.lease_seconds,
            )
            outcomes = []
            for delivery in deliveries:
                outcomes.append(self.process_delivery(delivery, cancel_event=cancel_event))
            with self._health_lock:
                now = time.time()
                self._health["last_poll_at"] = now
                self._health["consecutive_errors"] = 0
                self._health["processed"] += len(outcomes)
                self._health["acknowledged"] += sum(item.state == "acknowledged" for item in outcomes)
                self._health["uncertain"] += sum(item.state in {"uncertain", "result_uncertain", "lease_lost"} for item in outcomes)
                self._health["failed"] += sum(item.state in {"failed_after_claim", "result_rejected"} for item in outcomes)
                if any(item.state == "acknowledged" for item in outcomes):
                    self._health["last_success_at"] = now
            return outcomes
        except Exception:
            self._record_error()
            raise

    def run_forever(
        self,
        *,
        stop_event: threading.Event,
        poll_interval_seconds: float = 2.0,
        batch_size: int = 1,
    ) -> None:
        """Poll until shutdown; database/transport failures back off without bypass."""
        if poll_interval_seconds < 0.25 or poll_interval_seconds > 60:
            raise ValueError("poll interval must be between 0.25 and 60 seconds")
        if not 1 <= batch_size <= 10:
            raise ValueError("batch size must be between 1 and 10")
        while not stop_event.is_set():
            try:
                outcomes = self.run_once(limit=batch_size, cancel_event=stop_event)
                if not outcomes:
                    stop_event.wait(poll_interval_seconds)
            except Exception:
                # No message is fabricated or acknowledged on infrastructure
                # errors. run_once records the failure; back off for recovery.
                stop_event.wait(min(30.0, poll_interval_seconds * 2))
