"""Tests for the signed validation dispatch orchestration boundary."""
from __future__ import annotations

from uuid import uuid4

import pytest

from omnis.validation_dispatch_orchestrator import (
    ValidationDispatchOrchestrationError,
    ValidationDispatchOrchestrator,
)


class Issuer:
    def __init__(self, events):
        self.events = events

    def issue(self, **kwargs):
        self.events.append(("issue", kwargs))
        return {
            "payload": {"attempt_id": kwargs.get("attempt_id") or str(uuid4())},
            "signature": "signed",
        }


class Ledger:
    def __init__(self, events, fail=False):
        self.events = events
        self.fail = fail

    def prepare(self, **kwargs):
        self.events.append(("prepare", kwargs))
        if self.fail:
            raise RuntimeError("database write failed")
        return {
            "tenant_id": kwargs["tenant_id"],
            "job_id": kwargs["job_id"],
            "attempt_id": kwargs["signed_manifest"]["payload"]["attempt_id"],
            "worker_id": kwargs["worker_id"],
            "manifest_sha256": "a" * 64,
            "state": "prepared",
        }


class Publisher:
    def __init__(self, ledger, events, fail=False):
        self.ledger = ledger
        self.events = events
        self.fail = fail

    def publish_prepared(self, **kwargs):
        self.events.append(("publish", kwargs))
        if self.fail:
            raise RuntimeError("broker outcome uncertain")
        return {
            "state": "published",
            "broker_message_id": "queue-" + kwargs["dispatch"]["attempt_id"],
        }


def setup(*, ledger_fail=False, publish_fail=False):
    events = []
    ledger = Ledger(events, fail=ledger_fail)
    orchestrator = ValidationDispatchOrchestrator(
        issuer=Issuer(events),
        ledger=ledger,
        publisher=Publisher(ledger, events, fail=publish_fail),
    )
    return orchestrator, events


def args():
    return {
        "tenant_id": str(uuid4()),
        "principal_id": str(uuid4()),
        "job_id": str(uuid4()),
        "worker_id": "worker-vm-17",
        "repository": "owner/repo",
        "base_commit_sha": "b" * 40,
        "proposal_sha256": "c" * 64,
        "patch_sha256": "d" * 64,
        "source_tree_sha256": "e" * 64,
        "profile_id": "python-ci",
    }


def test_dispatch_orders_nonce_manifest_then_ledger_then_queue():
    orchestrator, events = setup()
    result = orchestrator.dispatch(**args())
    assert [event[0] for event in events] == ["issue", "prepare", "publish"]
    assert result["state"] == "published"
    assert result["manifest_sha256"] == "a" * 64
    assert "signed_manifest" not in result


def test_dispatch_never_publishes_when_manifest_persistence_fails():
    orchestrator, events = setup(ledger_fail=True)
    with pytest.raises(ValidationDispatchOrchestrationError, match="fresh attempt"):
        orchestrator.dispatch(**args())
    assert [event[0] for event in events] == ["issue", "prepare"]


def test_dispatch_never_reuses_attempt_after_uncertain_publication():
    orchestrator, events = setup(publish_fail=True)
    with pytest.raises(ValidationDispatchOrchestrationError, match="do not reuse"):
        orchestrator.dispatch(**args())
    assert [event[0] for event in events] == ["issue", "prepare", "publish"]


def test_orchestrator_requires_publisher_to_share_exact_ledger():
    events = []
    ledger = Ledger(events)
    other = Ledger(events)
    with pytest.raises(ValueError, match="share the same"):
        ValidationDispatchOrchestrator(
            issuer=Issuer(events), ledger=ledger, publisher=Publisher(other, events)
        )


def test_dispatch_preserves_scheduler_reserved_attempt_identifier():
    orchestrator, events = setup()
    attempt_id = str(uuid4())
    result = orchestrator.dispatch(**args(), attempt_id=attempt_id)
    assert events[0][1]["attempt_id"] == attempt_id
    assert result["attempt_id"] == attempt_id


def test_dispatch_runs_prepublication_gate_after_prepare_and_before_queue():
    orchestrator, events = setup()
    observed = []

    def gate(prepared, manifest):
        events.append(("artifact_gate", {"attempt_id": prepared["attempt_id"]}))
        observed.append((prepared["state"], manifest["payload"]["attempt_id"]))

    result = orchestrator.dispatch(**args(), before_publish=gate)
    assert [event[0] for event in events] == ["issue", "prepare", "artifact_gate", "publish"]
    assert observed == [("prepared", result["attempt_id"])]


def test_dispatch_never_publishes_when_prepublication_gate_fails():
    orchestrator, events = setup()

    def gate(_prepared, _manifest):
        events.append(("artifact_gate", {}))
        raise RuntimeError("artifact receipt mismatch")

    with pytest.raises(ValidationDispatchOrchestrationError, match="pre-publication gate"):
        orchestrator.dispatch(**args(), before_publish=gate)
    assert [event[0] for event in events] == ["issue", "prepare", "artifact_gate"]
