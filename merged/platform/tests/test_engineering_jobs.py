"""Engineering proposal validation and tenant API authorization tests."""

import pytest
from fastapi.testclient import TestClient

from omnis import api
from omnis.audit import AuditLog
from omnis.engineering_jobs import EngineeringJobError, EngineeringJobStore
from omnis.identity import Principal

TOKEN = "omnis_live_" + "A" * 48
TENANT = "a3d7a1b4-1b2c-4d5e-8f90-123456789abc"
OPERATOR = Principal(TENANT, "1a2b3c4d-5e6f-4789-8abc-123456789abc",
                     "operator@example.test", "Operator", "operator", TOKEN[:32])
ADMIN = Principal(TENANT, "2a2b3c4d-5e6f-4789-8abc-123456789abc",
                  "admin@example.test", "Admin", "admin", TOKEN[:32])
READER = Principal(TENANT, "3a2b3c4d-5e6f-4789-8abc-123456789abc",
                   "reader@example.test", "Reader", "reader", TOKEN[:32])

PROPOSAL = {
    "title": "Harden API input validation",
    "objective": "Add strict validation to the repository API boundary.",
    "repository": "Leonydis138/all-projects",
    "base_ref": "main",
    "plan": ["Inspect current request models", "Add validation and tests"],
    "patch": "",
}


def test_proposal_hash_is_deterministic_and_patch_is_not_executed():
    normalized, digest = EngineeringJobStore.validate_proposal(PROPOSAL)
    reordered, digest2 = EngineeringJobStore.validate_proposal(dict(reversed(list(PROPOSAL.items()))))
    assert normalized == reordered
    assert digest == digest2
    assert len(digest) == 64
    assert normalized["patch"] == ""


@pytest.mark.parametrize("changes", [
    {"repository": "../outside"},
    {"repository": "owner/name/extra"},
    {"base_ref": "../../main"},
    {"base_ref": ""},
    {"base_ref": "@"},
    {"base_ref": "-option"},
    {"base_ref": "refs//heads/main"},
    {"base_ref": "refs/heads/.hidden"},
    {"base_ref": "refs/heads/release.lock"},
    {"base_ref": "refs/heads/name with spaces"},
    {"base_ref": "refs/heads/name~1"},
    {"base_ref": "refs/heads/name\\segment"},
    {"plan": []},
    {"patch": "x" * 100001},
    {"objective": " "},
])
def test_invalid_proposals_are_rejected(changes):
    proposal = {**PROPOSAL, **changes}
    with pytest.raises(EngineeringJobError):
        EngineeringJobStore.validate_proposal(proposal)


def test_operator_can_create_proposal_but_cannot_approve(monkeypatch):
    class Store:
        created = None

        def create(self, tenant_id, actor_id, proposal, audit):
            self.created = (tenant_id, actor_id, proposal)
            return {"job_id": "job-1", "status": "proposed", "proposal_sha256": "a" * 64,
                    "proposal": proposal}

    store = Store()
    tenant_audit = AuditLog()
    monkeypatch.setattr(api, "tenant_engineering_jobs", store)
    monkeypatch.setattr(api, "tenant_audit", tenant_audit)
    monkeypatch.setattr(api, "audit", AuditLog())
    monkeypatch.setattr(api, "gated", lambda *args, **kwargs: {"allowed": True})
    current = {"principal": OPERATOR}
    monkeypatch.setattr(api, "authenticate_api_key", lambda token, tenant: current["principal"])
    client = TestClient(api.app)
    headers = {"Authorization": f"Bearer {TOKEN}", "X-OMNIS-Tenant": TENANT}

    created = client.post("/v1/tenant/engineering/jobs", headers=headers, json=PROPOSAL)
    assert created.status_code == 200
    assert created.json()["job"]["status"] == "proposed"
    assert store.created[0:2] == (TENANT, OPERATOR.principal_id)

    current["principal"] = OPERATOR
    denied = client.post("/v1/tenant/engineering/jobs/job-1/decision", headers=headers,
                         json={"decision": "approved", "note": "Reviewed and accepted"})
    assert denied.status_code == 403


def test_admin_can_record_human_decision_but_no_execution_route_exists(monkeypatch):
    class Store:
        decision = None

        def decide(self, tenant_id, actor_id, job_id, decision, note, audit):
            self.decision = (tenant_id, actor_id, job_id, decision, note)
            return {"job_id": job_id, "status": decision, "decided_by": actor_id}

    store = Store()
    monkeypatch.setattr(api, "tenant_engineering_jobs", store)
    monkeypatch.setattr(api, "tenant_audit", AuditLog())
    monkeypatch.setattr(api, "audit", AuditLog())
    monkeypatch.setattr(api, "gated", lambda *args, **kwargs: {"allowed": True})
    monkeypatch.setattr(api, "authenticate_api_key", lambda token, tenant: ADMIN)
    client = TestClient(api.app)
    headers = {"Authorization": f"Bearer {TOKEN}", "X-OMNIS-Tenant": TENANT}
    response = client.post("/v1/tenant/engineering/jobs/job-1/decision", headers=headers,
                           json={"decision": "approved", "note": "Reviewed and accepted"})
    assert response.status_code == 200
    assert store.decision == (TENANT, ADMIN.principal_id, "job-1", "approved", "Reviewed and accepted")
    assert not any("/v1/tenant/engineering/jobs/" in route.path and route.path.endswith("/execute") for route in api.app.routes)


def test_reader_cannot_create_engineering_proposal(monkeypatch):
    monkeypatch.setattr(api, "tenant_audit", AuditLog())
    monkeypatch.setattr(api, "audit", AuditLog())
    monkeypatch.setattr(api, "authenticate_api_key", lambda token, tenant: READER)
    response = TestClient(api.app).post(
        "/v1/tenant/engineering/jobs",
        headers={"Authorization": f"Bearer {TOKEN}", "X-OMNIS-Tenant": TENANT},
        json=PROPOSAL,
    )
    assert response.status_code == 403

def test_reader_can_inspect_jobs_without_proposal_or_approval_rights(monkeypatch):
    class Store:
        def list(self, tenant_id, actor_id, limit):
            return []

    monkeypatch.setattr(api, "tenant_engineering_jobs", Store())
    monkeypatch.setattr(api, "tenant_audit", AuditLog())
    monkeypatch.setattr(api, "audit", AuditLog())
    monkeypatch.setattr(api, "authenticate_api_key", lambda token, tenant: READER)
    client = TestClient(api.app)
    headers = {"Authorization": f"Bearer {TOKEN}", "X-OMNIS-Tenant": TENANT}
    listed = client.get("/v1/tenant/engineering/jobs", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["jobs"] == []
    denied = client.post("/v1/tenant/engineering/jobs", headers=headers, json=PROPOSAL)
    assert denied.status_code == 403
