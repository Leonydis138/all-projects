from fastapi.testclient import TestClient

from omnis import api
from omnis.audit import AuditLog
from omnis.identity import Principal


TENANT = "a3d7a1b4-1b2c-4d5e-8f90-123456789abc"
TOKEN = "omnis_live_" + "A" * 48
OPERATOR = Principal(TENANT, "1a2b3c4d-5e6f-4789-8abc-123456789abc",
                     "operator@example.test", "Operator", "operator", TOKEN[:32])
READER = Principal(TENANT, "3a2b3c4d-5e6f-4789-8abc-123456789abc",
                   "reader@example.test", "Reader", "reader", TOKEN[:32])


def test_operator_can_submit_analysis_and_result_is_durable_record(monkeypatch):
    class Store:
        created = None

        def create(self, tenant_id, actor_id, analysis, audit):
            self.created = (tenant_id, actor_id, analysis)
            return {"analysis_id": "analysis-1", "tenant_id": tenant_id, "analysis": analysis}

    store = Store()
    monkeypatch.setattr(api, "tenant_code_analysis", store)
    monkeypatch.setattr(api, "tenant_audit", AuditLog())
    monkeypatch.setattr(api, "audit", AuditLog())
    monkeypatch.setattr(api, "authenticate_api_key", lambda token, tenant: OPERATOR)
    monkeypatch.setattr(api, "gated", lambda *args, **kwargs: {"allowed": True})
    client = TestClient(api.app)
    response = client.post(
        "/v1/tenant/code-analysis",
        headers={"Authorization": f"Bearer {TOKEN}", "X-OMNIS-Tenant": TENANT},
        json={"code": "eval(user_input)", "filename": "src/app.js", "language": "javascript"},
    )
    assert response.status_code == 201
    assert response.json()["record"]["analysis"]["source_executed"] is False
    assert store.created[0:2] == (TENANT, OPERATOR.principal_id)


def test_reader_cannot_submit_but_can_list_analysis(monkeypatch):
    class Store:
        def list(self, tenant_id, actor_id, limit):
            return []

    monkeypatch.setattr(api, "tenant_code_analysis", Store())
    monkeypatch.setattr(api, "tenant_audit", AuditLog())
    monkeypatch.setattr(api, "audit", AuditLog())
    monkeypatch.setattr(api, "authenticate_api_key", lambda token, tenant: READER)
    monkeypatch.setattr(api, "gated", lambda *args, **kwargs: {"allowed": True})
    client = TestClient(api.app)
    headers = {"Authorization": f"Bearer {TOKEN}", "X-OMNIS-Tenant": TENANT}
    denied = client.post("/v1/tenant/code-analysis", headers=headers,
                         json={"code": "print('x')", "filename": "x.py", "language": "python"})
    listed = client.get("/v1/tenant/code-analysis", headers=headers)
    assert denied.status_code == 403
    assert listed.status_code == 200
    assert listed.json()["records"] == []


def test_analysis_rejects_oversized_or_invalid_payload(monkeypatch):
    monkeypatch.setattr(api, "tenant_code_analysis", object())
    monkeypatch.setattr(api, "tenant_audit", AuditLog())
    monkeypatch.setattr(api, "audit", AuditLog())
    monkeypatch.setattr(api, "authenticate_api_key", lambda token, tenant: OPERATOR)
    client = TestClient(api.app)
    headers = {"Authorization": f"Bearer {TOKEN}", "X-OMNIS-Tenant": TENANT}
    response = client.post("/v1/tenant/code-analysis", headers=headers,
                           json={"code": "x" * 65537, "filename": "x.py", "language": "python"})
    assert response.status_code == 422
