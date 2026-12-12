from types import SimpleNamespace
from uuid import uuid4

import pytest

from omnis.circleci_attempt_authorizer import (
    CircleCIAttemptAuthorizationError,
    PostgresCircleCIAttemptAuthorizer,
)
from omnis.postgres_circleci_pipeline_dispatch import PostgresCircleCIPipelineDispatchLedger

TENANT = str(uuid4())
PRINCIPAL = str(uuid4())
ATTEMPT = str(uuid4())
PROJECT = str(uuid4())
PIPELINE = str(uuid4())
WORKFLOW = str(uuid4())
JOB = str(uuid4())
SLUG = "circleci/00000000-0000-0000-0000-000000000001/00000000-0000-0000-0000-000000000002"


class FakeLedger:
    def __init__(self, **overrides):
        self.row = {
            "tenant_id": TENANT,
            "attempt_id": ATTEMPT,
            "circleci_project_id": PROJECT,
            "circleci_project_slug": SLUG,
            "worker_id": "trusted-worker",
            "state": "triggered",
            "parent_attempt_state": "running",
            "circleci_pipeline_id": PIPELINE,
        }
        self.row.update(overrides)
        self.calls = []

    def get(self, **kwargs):
        self.calls.append(kwargs)
        return dict(self.row)


class FakeCircleCI:
    def __init__(self, *, job_name="omnis-validation-worker", job_status="running"):
        self.calls = []
        self.job_name = job_name
        self.job_status = job_status

    def __call__(self, path, *, params=None):
        self.calls.append((path, params))
        if path == f"/pipeline/{PIPELINE}":
            return {"id": PIPELINE, "project_slug": SLUG}
        if path == f"/pipeline/{PIPELINE}/workflow":
            return {"items": [{"id": WORKFLOW, "pipeline_id": PIPELINE}], "next_page_token": None}
        if path == f"/workflow/{WORKFLOW}":
            return {"id": WORKFLOW, "pipeline_id": PIPELINE}
        if path == f"/workflow/{WORKFLOW}/job":
            return {"items": [{
                "id": JOB, "name": self.job_name, "status": self.job_status,
            }], "next_page_token": None}
        raise AssertionError(path)


def build(ledger=None, api=None):
    return PostgresCircleCIAttemptAuthorizer(
        ledger=ledger or FakeLedger(),
        get_json=api or FakeCircleCI(),
        tenant_id=TENANT,
        principal_id=PRINCIPAL,
        worker_id="trusted-worker",
        expected_job_name="omnis-validation-worker",
        expected_project_slug=SLUG,
    )


def test_authorizes_only_confirmed_tenant_scoped_pipeline_lineage():
    ledger = FakeLedger()
    authorize = build(ledger)
    identity = SimpleNamespace(project_id=PROJECT, workflow_id=WORKFLOW, job_id=JOB)
    assert authorize(identity, ATTEMPT) == "trusted-worker"
    assert ledger.calls == [{
        "tenant_id": TENANT,
        "principal_id": PRINCIPAL,
        "attempt_id": ATTEMPT,
    }]


@pytest.mark.parametrize("state", ["prepared", "triggering", "rejected", "uncertain"])
def test_rejects_dispatch_without_confirmed_trigger(state):
    authorize = build(FakeLedger(state=state))
    identity = SimpleNamespace(project_id=PROJECT, workflow_id=WORKFLOW, job_id=JOB)
    with pytest.raises(CircleCIAttemptAuthorizationError, match="no confirmed"):
        authorize(identity, ATTEMPT)


@pytest.mark.parametrize("parent_state", ["passed", "failed", "blocked", "cancelled", "timed_out", "infrastructure_error", "abandoned", "prepared", "publishing"])
def test_rejects_terminal_abandoned_or_not_yet_active_parent_attempt(parent_state):
    api = FakeCircleCI()
    authorize = build(FakeLedger(parent_attempt_state=parent_state), api)
    identity = SimpleNamespace(project_id=PROJECT, workflow_id=WORKFLOW, job_id=JOB)
    with pytest.raises(CircleCIAttemptAuthorizationError, match="parent validation attempt"):
        authorize(identity, ATTEMPT)
    assert api.calls == []


def test_rejects_project_mismatch_before_circleci_api_lookup():
    authorize = build()
    identity = SimpleNamespace(project_id=str(uuid4()), workflow_id=WORKFLOW, job_id=JOB)
    with pytest.raises(CircleCIAttemptAuthorizationError, match="project"):
        authorize(identity, ATTEMPT)


def test_rejects_attempt_assigned_to_a_different_worker_before_circleci_lookup():
    api = FakeCircleCI()
    authorize = PostgresCircleCIAttemptAuthorizer(
        ledger=FakeLedger(worker_id="another-worker"),
        get_json=api,
        tenant_id=TENANT,
        principal_id=PRINCIPAL,
        worker_id="trusted-worker",
        expected_job_name="omnis-validation-worker",
    )
    identity = SimpleNamespace(project_id=PROJECT, workflow_id=WORKFLOW, job_id=JOB)

    with pytest.raises(CircleCIAttemptAuthorizationError, match="worker"):
        authorize(identity, ATTEMPT)

    assert api.calls == []


def test_rejects_pipeline_lineage_mismatch():
    class WrongPipeline(FakeCircleCI):
        def __call__(self, path, *, params=None):
            if path == f"/pipeline/{PIPELINE}/workflow":
                return {"items": [{"id": str(uuid4()), "pipeline_id": PIPELINE}], "next_page_token": None}
            return super().__call__(path, params=params)
    authorize = PostgresCircleCIAttemptAuthorizer(
        ledger=FakeLedger(), get_json=WrongPipeline(), tenant_id=TENANT,
        principal_id=PRINCIPAL, worker_id="trusted-worker",
        expected_job_name="omnis-validation-worker",
    )
    identity = SimpleNamespace(project_id=PROJECT, workflow_id=WORKFLOW, job_id=JOB)
    with pytest.raises(CircleCIAttemptAuthorizationError, match="lineage"):
        authorize(identity, ATTEMPT)


@pytest.mark.parametrize(
    ("api", "message"),
    [
        (FakeCircleCI(job_name="unrelated-build"), "job name"),
        (FakeCircleCI(job_status="success"), "not currently running"),
    ],
)
def test_rejects_unexpected_or_inactive_circleci_job(api, message):
    authorize = build(api=api)
    identity = SimpleNamespace(project_id=PROJECT, workflow_id=WORKFLOW, job_id=JOB)
    with pytest.raises(CircleCIAttemptAuthorizationError, match=message):
        authorize(identity, ATTEMPT)


def test_rejects_malformed_attempt_before_database_lookup():
    ledger = FakeLedger()
    authorize = build(ledger)
    identity = SimpleNamespace(project_id=PROJECT, workflow_id=WORKFLOW, job_id=JOB)
    with pytest.raises(CircleCIAttemptAuthorizationError, match="canonical UUID"):
        authorize(identity, "not-a-uuid")
    assert ledger.calls == []


def test_rejects_row_scope_mismatch():
    authorize = build(FakeLedger(tenant_id=str(uuid4())))
    identity = SimpleNamespace(project_id=PROJECT, workflow_id=WORKFLOW, job_id=JOB)
    with pytest.raises(CircleCIAttemptAuthorizationError, match="scope"):
        authorize(identity, ATTEMPT)



def test_postgres_dispatch_lookup_returns_parent_worker_assignment():
    statements = []
    row = {"tenant_id": TENANT, "attempt_id": ATTEMPT, "worker_id": "trusted-worker"}

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement, params=None):
            statements.append(statement)

        def fetchone(self):
            return dict(row)

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return Cursor()

    ledger = PostgresCircleCIPipelineDispatchLedger(
        "postgresql://unused",
        connect_factory=Connection,
    )
    result = ledger.get(tenant_id=TENANT, principal_id=PRINCIPAL, attempt_id=ATTEMPT)

    select = next(statement for statement in statements if "SELECT dispatch.dispatch_id" in statement)
    assert "JOIN omnis.tenant_validation_dispatch AS parent" in select
    assert "parent.worker_id" in select
    assert "parent.state AS parent_attempt_state" in select
    assert result["worker_id"] == "trusted-worker"


def test_rejects_persisted_project_slug_outside_configured_circleci_project():
    authorize = PostgresCircleCIAttemptAuthorizer(
        ledger=FakeLedger(circleci_project_slug="gh/attacker/fork"),
        get_json=FakeCircleCI(),
        tenant_id=TENANT,
        principal_id=PRINCIPAL,
        worker_id="trusted-worker",
        expected_job_name="omnis-validation-worker",
        expected_project_slug=SLUG,
    )
    identity = SimpleNamespace(project_id=PROJECT, workflow_id=WORKFLOW, job_id=JOB)
    with pytest.raises(CircleCIAttemptAuthorizationError, match="does not match configured project"):
        authorize(identity, ATTEMPT)
