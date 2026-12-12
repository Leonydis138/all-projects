import json
from uuid import uuid4

import pytest

from omnis.circleci_pipeline_publisher import CircleCIPipelineDispatchPublisher
from omnis.circleci_pipeline_trigger import CircleCIPipelineTrigger, _fingerprint
from omnis.validation_dispatch_publisher import ValidationDispatchPublishError


TENANT = str(uuid4())
PRINCIPAL = str(uuid4())
JOB = str(uuid4())
ATTEMPT = str(uuid4())
WORKER = "circleci-worker-01"
MANIFEST = "a" * 64
SNAPSHOT = "b" * 64
PATCH = "c" * 64
PROJECT_ID = str(uuid4())
DEFINITION_ID = str(uuid4())
PIPELINE_ID = str(uuid4())


class FakeParentLedger:
    def __init__(self):
        self.row = {
            "tenant_id": TENANT,
            "job_id": JOB,
            "attempt_id": ATTEMPT,
            "worker_id": WORKER,
            "manifest_sha256": MANIFEST,
            "state": "prepared",
        }
        self.abandonments = []

    def begin_publish(self, **kwargs):
        assert kwargs == {"tenant_id": TENANT, "principal_id": PRINCIPAL, "attempt_id": ATTEMPT}
        assert self.row["state"] == "prepared"
        self.row["state"] = "publishing"
        return dict(self.row)

    def mark_published(self, *, tenant_id, principal_id, attempt_id, broker_message_id):
        assert self.row["state"] == "publishing"
        self.row.update(state="published", broker_message_id=broker_message_id)
        return dict(self.row)

    def abandon(self, *, tenant_id, principal_id, attempt_id, failure_code):
        self.row.update(state="abandoned", failure_code=failure_code)
        self.abandonments.append(failure_code)
        return dict(self.row)


class FakeCircleCILedger:
    def __init__(self, parent):
        self.parent = parent
        self.row = None

    def prepare(self, **kwargs):
        body = {
            "definition_id": kwargs["pipeline_definition_id"],
            "config": {"branch": "main"},
            "checkout": {"branch": "main"},
            "parameters": {
                "omnis_attempt_id": kwargs["attempt_id"],
                "omnis_snapshot_sha256": kwargs["snapshot_sha256"],
                "omnis_patch_sha256": kwargs["patch_sha256"],
            },
        }
        self.row = {
            "tenant_id": kwargs["tenant_id"],
            "attempt_id": kwargs["attempt_id"],
            "circleci_project_id": kwargs["project_id"],
            "circleci_project_slug": kwargs["project_slug"],
            "pipeline_definition_id": kwargs["pipeline_definition_id"],
            "checkout_source": kwargs["checkout_source"],
            "checkout_ref": kwargs["checkout_ref"],
            "config_source": kwargs["config_source"],
            "config_ref": kwargs["config_ref"],
            "snapshot_sha256": kwargs["snapshot_sha256"],
            "patch_sha256": kwargs["patch_sha256"],
            "request_fingerprint": _fingerprint(body),
            "state": "prepared",
        }
        return dict(self.row)

    def get(self, **kwargs):
        return {**self.row, "parent_attempt_state": self.parent.row["state"]}

    def begin_trigger(self, **kwargs):
        assert self.parent.row["state"] == "published"
        self.row["state"] = "triggering"
        return dict(self.row)

    def mark_triggered(self, *, pipeline_id, **kwargs):
        self.row.update(state="triggered", circleci_pipeline_id=pipeline_id)
        return dict(self.row)

    def mark_rejected(self, *, failure_code, **kwargs):
        self.row.update(state="rejected", failure_code=failure_code)
        return dict(self.row)

    def mark_uncertain(self, *, failure_code, **kwargs):
        self.row.update(state="uncertain", failure_code=failure_code)
        return dict(self.row)


def build(transport):
    parent = FakeParentLedger()
    circleci = FakeCircleCILedger(parent)
    trigger = CircleCIPipelineTrigger(
        ledger=circleci,
        project_slug="gh/owner/repository",
        project_id=PROJECT_ID,
        pipeline_definition_id=DEFINITION_ID,
        checkout_source="owner/repository",
        checkout_ref="refs/heads/main",
        config_source="owner/repository",
        config_ref="refs/heads/main",
        api_token="test-circleci-token",
        transport=transport,
    )
    publisher = CircleCIPipelineDispatchPublisher(
        ledger=parent, circleci_ledger=circleci, trigger=trigger
    )
    dispatch = {
        "tenant_id": TENANT,
        "job_id": JOB,
        "attempt_id": ATTEMPT,
        "worker_id": WORKER,
        "manifest_sha256": MANIFEST,
        "source_tree_sha256": SNAPSHOT,
        "patch_sha256": PATCH,
        "state": "prepared",
    }
    return publisher, parent, circleci, dispatch


def test_publisher_marks_parent_published_before_triggering_circleci():
    def transport(**kwargs):
        return 201, json.dumps({"id": PIPELINE_ID}).encode()

    publisher, parent, circleci, dispatch = build(transport)
    result = publisher.publish_prepared(
        tenant_id=TENANT, principal_id=PRINCIPAL, dispatch=dispatch
    )

    assert result["state"] == "published"
    assert result["circleci_pipeline_id"] == PIPELINE_ID
    assert result["broker_message_id"] == "circleci-attempt:" + ATTEMPT
    assert parent.row["state"] == "published"
    assert circleci.row["state"] == "triggered"
    assert circleci.row["circleci_pipeline_id"] == PIPELINE_ID


def test_publisher_abandons_parent_after_definitive_circleci_rejection():
    def transport(**kwargs):
        return 403, b'{"message":"forbidden"}'

    publisher, parent, circleci, dispatch = build(transport)
    with pytest.raises(ValidationDispatchPublishError, match="abandoned"):
        publisher.publish_prepared(
            tenant_id=TENANT, principal_id=PRINCIPAL, dispatch=dispatch
        )

    assert circleci.row["state"] == "rejected"
    assert parent.row["state"] == "abandoned"
    assert parent.abandonments == ["circleci_trigger_rejected"]


def test_publisher_abandons_parent_after_ambiguous_circleci_transport():
    def transport(**kwargs):
        raise TimeoutError("timeout")

    publisher, parent, circleci, dispatch = build(transport)
    with pytest.raises(ValidationDispatchPublishError, match="abandoned"):
        publisher.publish_prepared(
            tenant_id=TENANT, principal_id=PRINCIPAL, dispatch=dispatch
        )

    assert circleci.row["state"] == "uncertain"
    assert parent.row["state"] == "abandoned"
    assert parent.abandonments == ["circleci_trigger_outcome_unknown"]


def test_publisher_rejects_missing_immutable_artifact_digests():
    publisher, parent, circleci, dispatch = build(
        lambda **kwargs: (201, json.dumps({"id": PIPELINE_ID}).encode())
    )
    dispatch.pop("source_tree_sha256")
    with pytest.raises(ValueError, match="source_tree_sha256"):
        publisher.publish_prepared(
            tenant_id=TENANT, principal_id=PRINCIPAL, dispatch=dispatch
        )
    assert parent.row["state"] == "prepared"
    assert circleci.row is None
