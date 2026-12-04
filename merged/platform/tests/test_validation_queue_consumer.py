from __future__ import annotations

import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest

from omnis.validation_queue_consumer import (
    DefinitiveClaimRejected,
    ValidationQueueConsumer,
)


def fixture(*, claim_error=None, result_error=None, renew_error=None, renewal_interval_seconds=2):
    tenant, job, attempt = (str(uuid4()) for _ in range(3))
    patch_digest = "a" * 64
    source_digest = "b" * 64
    message = {
        "schema": "omnis-validation-dispatch-v1",
        "tenant_id": tenant,
        "job_id": job,
        "attempt_id": attempt,
        "worker_id": "worker-ci-01",
        "manifest_sha256": "c" * 64,
    }
    delivery = {
        "queue_id": str(uuid4()),
        "lease_token": str(uuid4()),
        "message": message,
    }
    manifest = {
        "payload": {
            "tenant_id": tenant,
            "job_id": job,
            "attempt_id": attempt,
            "audience": "worker-ci-01",
            "profile_id": "python-ci",
            "source_tree_sha256": source_digest,
            "patch_sha256": patch_digest,
        },
        "signature": {"key_id": "scheduler-key", "value": "signature"},
    }

    class Queue:
        def __init__(self):
            self.acks = []
            self.releases = []
            self.renewals = []
            self.renewal_attempted = threading.Event()

        def receive(self, **kwargs):
            return [delivery]

        def renew(self, **kwargs):
            self.renewals.append(kwargs)
            self.renewal_attempted.set()
            if renew_error:
                raise renew_error

        def acknowledge(self, **kwargs):
            self.acks.append(kwargs)

        def release(self, **kwargs):
            self.releases.append(kwargs)

    class Artifacts:
        def __init__(self):
            self.deleted = []

        def get(self, attempt_id, *, expected_source_tree_sha256, expected_patch_sha256):
            assert attempt_id == attempt
            assert expected_source_tree_sha256 == source_digest
            assert expected_patch_sha256 == patch_digest
            return SimpleNamespace(
                snapshot_path="/private/artifacts/snapshot",
                patch="fixed patch",
                source_tree_sha256=source_digest,
                patch_sha256=patch_digest,
            )

        def delete(self, attempt_id):
            self.deleted.append(attempt_id)

    class Worker:
        def __init__(self):
            self.calls = []

        def execute(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "payload": {"attempt_id": attempt, "status": "passed"},
                "signature": {"value": "signed"},
            }

    queue = Queue()
    artifacts = Artifacts()
    worker = Worker()
    submitted = []

    def claim_transport(envelope, token):
        assert token == "claim-token"
        if claim_error:
            raise claim_error
        return {
            "tenant_id": tenant,
            "job_id": job,
            "attempt_id": attempt,
            "worker_id": "worker-ci-01",
            "manifest_sha256": message["manifest_sha256"],
            "signed_manifest": manifest,
        }

    def result_transport(envelope, token):
        assert token == "result-token"
        if result_error:
            raise result_error
        submitted.append(envelope)
        return {
            "validation_id": str(uuid4()),
            "tenant_id": tenant,
            "job_id": job,
            "attempt_id": attempt,
            "status": "passed",
            "idempotent_replay": False,
        }

    consumer = ValidationQueueConsumer(
        queue=queue,
        artifact_store=artifacts,
        signed_worker=worker,
        worker_id="worker-ci-01",
        consumer_id="consumer-ci-01",
        policy_resolver=lambda profile_id: ("policy", profile_id),
        claim_transport=claim_transport,
        result_transport=result_transport,
        claim_credential=lambda attempt_id: "claim-token",
        result_credential=lambda attempt_id: "result-token",
        lease_seconds=6,
        renewal_interval_seconds=renewal_interval_seconds,
    )
    return consumer, queue, artifacts, worker, submitted, attempt


def test_consumer_claims_executes_submits_then_acknowledges_and_cleans_artifact():
    consumer, queue, artifacts, worker, submitted, attempt = fixture()

    outcome = consumer.run_once()[0]

    assert outcome.state == "acknowledged"
    assert outcome.attempt_id == attempt
    assert len(worker.calls) == 1
    assert len(submitted) == 1
    assert submitted[0]["schema"] == "omnis-validation-result-submission-v1"
    assert len(queue.acks) == 1
    assert queue.releases == []
    assert artifacts.deleted == [attempt]


def test_ambiguous_claim_is_not_released_or_acknowledged():
    consumer, queue, artifacts, worker, submitted, _ = fixture(
        claim_error=TimeoutError("response lost")
    )

    outcome = consumer.run_once()[0]

    assert outcome.state == "uncertain"
    assert queue.releases == []
    assert queue.acks == []
    assert worker.calls == []
    assert submitted == []
    assert artifacts.deleted == []


def test_definitive_claim_rejection_releases_delivery():
    consumer, queue, artifacts, worker, submitted, _ = fixture(
        claim_error=DefinitiveClaimRejected("not claimable")
    )

    outcome = consumer.run_once()[0]

    assert outcome.state == "released"
    assert len(queue.releases) == 1
    assert queue.acks == []
    assert worker.calls == []
    assert submitted == []


def test_result_transport_failure_does_not_acknowledge_or_delete_artifact():
    consumer, queue, artifacts, worker, submitted, attempt = fixture(
        result_error=TimeoutError("collector response lost")
    )

    outcome = consumer.run_once()[0]

    assert outcome.state == "result_uncertain"
    assert queue.acks == []
    assert queue.releases == []
    assert len(worker.calls) == 1
    assert submitted == []
    assert artifacts.deleted == []


def test_claim_response_attempt_or_worker_mismatch_fails_closed():
    consumer, queue, artifacts, worker, submitted, _ = fixture()
    original = consumer.claim_transport

    def mismatched(envelope, token):
        response = original(envelope, token)
        response["worker_id"] = "another-worker"
        return response

    consumer.claim_transport = mismatched
    outcome = consumer.run_once()[0]

    assert outcome.state == "failed_after_claim"
    assert queue.acks == []
    assert queue.releases == []
    assert worker.calls == []
    assert submitted == []


def _collector_receipt(tenant, job, attempt, **overrides):
    receipt = {
        "validation_id": str(uuid4()),
        "tenant_id": tenant,
        "job_id": job,
        "attempt_id": attempt,
        "status": "passed",
        "idempotent_replay": False,
    }
    receipt.update(overrides)
    return receipt


@pytest.mark.parametrize(
    "receipt_kind",
    ["none", "empty", "accepted_flag_only", "wrong_attempt", "wrong_tenant",
     "wrong_job", "missing_validation_id", "invalid_validation_id", "invalid_replay_flag"],
)
def test_invalid_collector_receipt_never_acknowledges_or_deletes_artifact(receipt_kind):
    consumer, queue, artifacts, worker, submitted, attempt = fixture()
    message = queue.receive()[0]["message"]
    receipt = _collector_receipt(message["tenant_id"], message["job_id"], attempt)
    if receipt_kind == "none":
        receipt = None
    elif receipt_kind == "empty":
        receipt = {}
    elif receipt_kind == "accepted_flag_only":
        receipt = {"accepted": True}
    elif receipt_kind == "wrong_attempt":
        receipt["attempt_id"] = str(uuid4())
    elif receipt_kind == "wrong_tenant":
        receipt["tenant_id"] = str(uuid4())
    elif receipt_kind == "wrong_job":
        receipt["job_id"] = str(uuid4())
    elif receipt_kind == "missing_validation_id":
        del receipt["validation_id"]
    elif receipt_kind == "invalid_validation_id":
        receipt["validation_id"] = "not-a-uuid"
    elif receipt_kind == "invalid_replay_flag":
        receipt["idempotent_replay"] = "false"
    consumer.result_transport = lambda envelope, token: receipt

    outcome = consumer.run_once()[0]

    assert outcome.state == "result_rejected"
    assert queue.acks == []
    assert queue.releases == []
    assert worker.calls
    assert artifacts.deleted == []


@pytest.mark.parametrize("status", ["failed", "blocked"])
def test_collector_receipt_status_must_match_signed_worker_result(status):
    consumer, queue, artifacts, worker, submitted, attempt = fixture()
    message = queue.receive()[0]["message"]
    consumer.result_transport = lambda envelope, token: _collector_receipt(
        message["tenant_id"],
        message["job_id"],
        attempt,
        status=status,
    )

    outcome = consumer.run_once()[0]

    assert outcome.state == "result_rejected"
    assert queue.acks == []
    assert queue.releases == []
    assert artifacts.deleted == []


@pytest.mark.parametrize("status", ["running", "pending", "unknown"])
def test_nonterminal_collector_receipt_never_acknowledges(status):
    consumer, queue, artifacts, worker, submitted, attempt = fixture()
    consumer.result_transport = lambda envelope, token: _collector_receipt(
        queue.receive()[0]["message"]["tenant_id"],
        queue.receive()[0]["message"]["job_id"],
        attempt,
        status=status,
    )

    outcome = consumer.run_once()[0]

    assert outcome.state == "result_rejected"
    assert queue.acks == []
    assert artifacts.deleted == []


def test_health_snapshot_tracks_poll_success_without_exposing_payloads():
    consumer, queue, artifacts, worker, submitted, _ = fixture()
    before = consumer.health_snapshot()
    assert before["live"] is True
    assert before["ready"] is False
    assert before["processed"] == 0

    consumer.run_once()
    after = consumer.health_snapshot()
    assert after["ready"] is True
    assert after["processed"] == 1
    assert after["acknowledged"] == 1
    assert after["last_success_at"] is not None
    assert "message" not in after
    assert "token" not in after



def test_lease_renewal_failure_cancels_active_worker_and_retains_delivery():
    import threading
    import time

    consumer, queue, artifacts, worker, submitted, attempt = fixture(
        renew_error=TimeoutError("lease renewal outcome unknown"),
        renewal_interval_seconds=1,
    )
    worker_started = threading.Event()
    observed_cancel = []

    def execute(**kwargs):
        cancellation = kwargs["cancel_event"]
        worker_started.set()
        renewal_observed = queue.renewal_attempted.wait(timeout=3)
        observed_cancel.append(renewal_observed and cancellation.is_set())
        return {
            "payload": {"attempt_id": attempt, "status": "passed"},
            "signature": {"value": "signed"},
        }

    worker.execute = execute
    outcome = consumer.run_once()[0]

    assert worker_started.is_set()
    assert observed_cancel == [True]
    assert outcome.state == "lease_lost"
    assert queue.acks == []
    assert queue.releases == []
    assert submitted == []
    assert artifacts.deleted == []


def test_lease_loss_during_credential_mint_prevents_claim_request():
    consumer, queue, artifacts, worker, submitted, _attempt = fixture(
        renew_error=TimeoutError("lease renewal outcome unknown"),
        renewal_interval_seconds=1,
    )
    claim_calls = []
    original_claim = consumer.claim_transport

    def wait_for_renewal_loss(attempt_id):
        assert queue.renewal_attempted.wait(timeout=3)
        return "claim-token"

    def record_claim(envelope, token):
        claim_calls.append(envelope)
        return original_claim(envelope, token)

    consumer.claim_credential = wait_for_renewal_loss
    consumer.claim_transport = record_claim
    outcome = consumer.run_once()[0]

    assert outcome.state == "lease_lost"
    assert claim_calls == []
    assert worker.calls == []
    assert submitted == []
    assert queue.acks == []
    assert queue.releases == []
    assert artifacts.deleted == []



def test_shutdown_during_credential_mint_prevents_claim_request():
    import threading

    consumer, queue, artifacts, worker, submitted, _attempt = fixture()
    cancelled = threading.Event()
    claim_calls = []
    original_claim = consumer.claim_transport

    def cancel_while_minting(attempt_id):
        cancelled.set()
        return "claim-token"

    def record_claim(envelope, token):
        claim_calls.append(envelope)
        return original_claim(envelope, token)

    consumer.claim_credential = cancel_while_minting
    consumer.claim_transport = record_claim
    outcome = consumer.run_once(cancel_event=cancelled)[0]

    assert outcome.state == "cancelled"
    assert claim_calls == []
    assert worker.calls == []
    assert submitted == []
    assert queue.acks == []
    assert queue.releases == []
    assert artifacts.deleted == []


def test_lease_loss_during_claim_prevents_validation_from_starting():
    consumer, queue, artifacts, worker, submitted, attempt = fixture(
        renew_error=TimeoutError("lease renewal outcome unknown"),
        renewal_interval_seconds=1,
    )
    original_claim = consumer.claim_transport

    def wait_for_renewal_loss(envelope, token):
        assert queue.renewal_attempted.wait(timeout=3)
        return original_claim(envelope, token)

    consumer.claim_transport = wait_for_renewal_loss
    outcome = consumer.run_once()[0]

    assert outcome.state == "lease_lost"
    assert worker.calls == []
    assert submitted == []
    assert queue.acks == []
    assert queue.releases == []
    assert artifacts.deleted == []

def test_shutdown_before_claim_releases_delivery_without_contacting_worker():
    import threading

    consumer, queue, artifacts, worker, submitted, attempt = fixture()
    cancelled = threading.Event()
    cancelled.set()
    delivery = queue.receive()[0]

    outcome = consumer.process_delivery(delivery, cancel_event=cancelled)

    assert outcome.state == "cancelled_before_claim"
    assert outcome.attempt_id == attempt
    assert len(queue.releases) == 1
    assert queue.acks == []
    assert worker.calls == []
    assert submitted == []
    assert artifacts.deleted == []
