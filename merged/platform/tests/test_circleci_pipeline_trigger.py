"""Contract tests for one-shot CircleCI pipeline triggering; no network calls."""
from __future__ import annotations

import json
from uuid import uuid4

import pytest

from omnis.postgres_circleci_pipeline_dispatch import PostgresCircleCIPipelineDispatchLedger
from omnis.circleci_pipeline_trigger import (
    CIRCLECI_WORKER_COST_ACK,
    CircleCIPipelineTrigger,
    CircleCIPipelineTriggerError,
    _fingerprint,
    _ref,
)


def dispatch_row():
    row = {
        "tenant_id": str(uuid4()),
        "attempt_id": str(uuid4()),
        "circleci_project_id": str(uuid4()),
        "circleci_project_slug": "gh/example/omnis",
        "pipeline_definition_id": str(uuid4()),
        "checkout_source": "example/omnis",
        "checkout_ref": "refs/heads/main",
        "config_source": "example/omnis",
        "config_ref": "refs/heads/main",
        "snapshot_sha256": "a" * 64,
        "patch_sha256": "b" * 64,
        "state": "prepared",
    }
    body = {
        "definition_id": row["pipeline_definition_id"],
        "config": {"branch": "main"},
        "checkout": {"branch": "main"},
        "parameters": {
            "omnis_attempt_id": row["attempt_id"],
            "omnis_snapshot_sha256": row["snapshot_sha256"],
            "omnis_patch_sha256": row["patch_sha256"],
            "run_omnis_circleci_attempt": True,
            "confirm_omnis_circleci_attempt_costs": CIRCLECI_WORKER_COST_ACK,
        },
    }
    row["request_fingerprint"] = _fingerprint(body)
    return row


class FakeLedger:
    def __init__(self, row):
        self.row = dict(row)
        self.events = []
        self.fail_mark_triggered = False

    def get(self, **kwargs):
        self.events.append(("get", kwargs))
        return dict(self.row)

    def begin_trigger(self, **kwargs):
        self.events.append(("begin_trigger", kwargs))
        self.row["state"] = "triggering"
        return dict(self.row)

    def mark_triggered(self, *, pipeline_id, **kwargs):
        self.events.append(("mark_triggered", {**kwargs, "pipeline_id": pipeline_id}))
        if self.fail_mark_triggered:
            raise RuntimeError("database unavailable")
        self.row.update(state="triggered", circleci_pipeline_id=pipeline_id)

    def mark_rejected(self, *, failure_code, **kwargs):
        self.events.append(("mark_rejected", {**kwargs, "failure_code": failure_code}))
        self.row.update(state="rejected", failure_code=failure_code)

    def mark_uncertain(self, *, failure_code, **kwargs):
        self.events.append(("mark_uncertain", {**kwargs, "failure_code": failure_code}))
        self.row.update(state="uncertain", failure_code=failure_code)


class FakeTransport:
    def __init__(self, status=201, payload=None, error=None):
        self.status = status
        self.payload = payload if payload is not None else {"id": str(uuid4())}
        self.error = error
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.status, json.dumps(self.payload).encode("utf-8")


def build(row, transport, ledger=None):
    return CircleCIPipelineTrigger(
        ledger=ledger or FakeLedger(row),
        project_slug=row["circleci_project_slug"],
        project_id=row["circleci_project_id"],
        pipeline_definition_id=row["pipeline_definition_id"],
        checkout_source=row["checkout_source"],
        checkout_ref=row["checkout_ref"],
        config_source=row["config_source"],
        config_ref=row["config_ref"],
        api_token="test-secret-token",
        transport=transport,
    )


def test_success_triggers_once_and_sends_only_three_nonsecret_parameters():
    row = dispatch_row()
    ledger, transport = FakeLedger(row), FakeTransport()
    trigger = build(row, transport, ledger)

    result = trigger.trigger_prepared(
        tenant_id=row["tenant_id"], principal_id=str(uuid4()), attempt_id=row["attempt_id"]
    )

    assert result["state"] == "triggered"
    assert ledger.row["state"] == "triggered"
    assert [event[0] for event in ledger.events] == ["get", "begin_trigger", "mark_triggered"]
    assert len(transport.calls) == 1
    request = transport.calls[0]
    assert request["url"].endswith("/project/gh/example/omnis/pipeline/run")
    assert request["headers"]["Authorization"] == "Bearer test-secret-token"
    assert set(request["json_body"]["parameters"]) == {
        "omnis_attempt_id", "omnis_snapshot_sha256", "omnis_patch_sha256",
        "run_omnis_circleci_attempt", "confirm_omnis_circleci_attempt_costs"
    }
    assert "test-secret-token" not in json.dumps(request["json_body"])


def test_transport_timeout_marks_uncertain_and_never_retries():
    row = dispatch_row()
    ledger, transport = FakeLedger(row), FakeTransport(error=TimeoutError("secret must not leak"))
    trigger = build(row, transport, ledger)

    with pytest.raises(CircleCIPipelineTriggerError, match="do not retry") as caught:
        trigger.trigger_prepared(
            tenant_id=row["tenant_id"], principal_id=str(uuid4()), attempt_id=row["attempt_id"]
        )

    assert caught.value.outcome_uncertain is True
    assert ledger.row["state"] == "uncertain"
    assert len(transport.calls) == 1
    assert "secret" not in str(caught.value)


def test_http_200_without_pipeline_is_a_definitive_non_creation():
    row = dispatch_row()
    ledger, transport = FakeLedger(row), FakeTransport(status=200, payload={"message": "pipeline not created"})
    trigger = build(row, transport, ledger)

    with pytest.raises(CircleCIPipelineTriggerError) as caught:
        trigger.trigger_prepared(
            tenant_id=row["tenant_id"], principal_id=str(uuid4()), attempt_id=row["attempt_id"]
        )

    assert caught.value.outcome_uncertain is False
    assert ledger.row["state"] == "rejected"
    assert ledger.row["failure_code"] == "circleci_no_pipeline_created"
    assert len(transport.calls) == 1


def test_definitive_provider_rejection_is_recorded_without_retry():
    row = dispatch_row()
    ledger, transport = FakeLedger(row), FakeTransport(status=401, payload={"message": "sensitive"})
    trigger = build(row, transport, ledger)

    with pytest.raises(CircleCIPipelineTriggerError) as caught:
        trigger.trigger_prepared(
            tenant_id=row["tenant_id"], principal_id=str(uuid4()), attempt_id=row["attempt_id"]
        )

    assert caught.value.outcome_uncertain is False
    assert ledger.row["state"] == "rejected"
    assert ledger.row["failure_code"] == "circleci_rejected_401"
    assert "sensitive" not in str(caught.value)


@pytest.mark.parametrize("payload", [{}, {"id": "not-a-uuid"}, {"id": str(uuid4()), "extra": "ignored"}])
def test_malformed_success_acknowledgement_is_uncertain(payload):
    row = dispatch_row()
    ledger, transport = FakeLedger(row), FakeTransport(payload=payload)
    trigger = build(row, transport, ledger)

    with pytest.raises(CircleCIPipelineTriggerError) as caught:
        trigger.trigger_prepared(
            tenant_id=row["tenant_id"], principal_id=str(uuid4()), attempt_id=row["attempt_id"]
        )

    assert caught.value.outcome_uncertain is True
    assert ledger.row["state"] == "uncertain"
    assert len(transport.calls) == 1


def test_operator_pinned_configuration_mismatch_fails_before_reservation_or_io():
    row = dispatch_row()
    ledger, transport = FakeLedger(row), FakeTransport()
    trigger = CircleCIPipelineTrigger(
        ledger=ledger, project_slug=row["circleci_project_slug"],
        project_id=row["circleci_project_id"],
        pipeline_definition_id=row["pipeline_definition_id"],
        checkout_source=row["checkout_source"], checkout_ref="refs/heads/other",
        config_source=row["config_source"], config_ref=row["config_ref"],
        api_token="test-secret-token", transport=transport,
    )

    with pytest.raises(CircleCIPipelineTriggerError, match="does not match"):
        trigger.trigger_prepared(
            tenant_id=row["tenant_id"], principal_id=str(uuid4()), attempt_id=row["attempt_id"]
        )

    assert [event[0] for event in ledger.events] == ["get"]
    assert transport.calls == []


def test_failed_pipeline_id_persistence_is_uncertain_and_not_retried():
    row = dispatch_row()
    ledger, transport = FakeLedger(row), FakeTransport()
    ledger.fail_mark_triggered = True
    trigger = build(row, transport, ledger)

    with pytest.raises(CircleCIPipelineTriggerError, match="do not retry") as caught:
        trigger.trigger_prepared(
            tenant_id=row["tenant_id"], principal_id=str(uuid4()), attempt_id=row["attempt_id"]
        )

    assert caught.value.outcome_uncertain is True
    assert len(transport.calls) == 1
    assert ledger.row["state"] == "uncertain"


@pytest.mark.parametrize(
    "value",
    [
        "refs/heads/",
        "refs/heads/@",
        "refs/heads/a//b",
        "refs/heads/a..b",
        "refs/heads/a@{1}",
        "refs/heads/.hidden",
        "refs/heads/a/.hidden",
        "refs/heads/trailing.",
        "refs/heads/name.lock",
        "refs/heads/a/name.LOCK",
        "refs/heads//leading",
        "refs/heads/trailing/",
        "refs/heads/back\\\\slash",
        "refs/heads/with space",
        "refs/heads/with~tilde",
        "refs/heads/with^caret",
        "refs/heads/with:colon",
        "refs/heads/with?question",
        "refs/heads/with*star",
        "refs/heads/with[bracket",
        "refs/heads/with\\\\tab",
        "refs/heads/with" + chr(9) + "control",
        "refs/tags/release" + chr(127),
    ],
)
def test_ref_rejects_git_forbidden_components_before_triggering(value):
    with pytest.raises(ValueError, match="invalid"):
        _ref(value, "checkout_ref")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("refs/heads/main", ("branch", "main")),
        ("refs/heads/release/2026.12", ("branch", "release/2026.12")),
        ("refs/tags/v1.2.3", ("tag", "v1.2.3")),
    ],
)
def test_ref_accepts_valid_branch_and_tag_paths(value, expected):
    assert _ref(value, "checkout_ref") == expected


def test_postgres_dispatch_fingerprint_includes_gated_worker_parameters():
    body = PostgresCircleCIPipelineDispatchLedger._request_body(
        attempt_id=str(uuid4()),
        snapshot_sha256="a" * 64,
        patch_sha256="b" * 64,
        definition_id=str(uuid4()),
        checkout_ref="refs/heads/main",
        config_ref="refs/heads/main",
    )
    assert body["parameters"]["run_omnis_circleci_attempt"] is True
    assert body["parameters"]["confirm_omnis_circleci_attempt_costs"] == CIRCLECI_WORKER_COST_ACK
