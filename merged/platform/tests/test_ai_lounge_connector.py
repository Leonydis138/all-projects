"""AI Lounge connector metadata and tenant-boundary contract tests."""

from fastapi.testclient import TestClient

from omnis import api
from omnis.identity import Principal
from omnis.ai_lounge import connector_descriptor


class _AuditStub:
    def __init__(self):
        self.events = []

    def record(self, event_type, payload, actor=None):
        self.events.append((event_type, payload, actor))


def test_connector_descriptor_uses_oauth_and_does_not_claim_proxy_support():
    descriptor = connector_descriptor()

    assert descriptor["endpoint"] == "https://mcp.lounge.ai/mcp"
    assert descriptor["transport"] == "streamable-http"
    assert descriptor["authentication"]["scheme"] == "OAuth 2.1"
    assert descriptor["authentication"]["pkce_required"] is True
    assert descriptor["omnis_proxy"]["enabled"] is False
    assert descriptor["availability"] == "external_mcp_client"
    assert descriptor["safety"]["explicit_user_request_required_for_mutations"] is True


def test_ai_lounge_metadata_route_is_tenant_authenticated_and_audited(monkeypatch):
    principal = Principal(
        tenant_id="11111111-1111-4111-8111-111111111111",
        principal_id="22222222-2222-4222-8222-222222222222",
        email="member@example.test",
        display_name="Test Member",
        role="reader",
        credential_prefix="omnis_live_test",
    )
    audit = _AuditStub()
    monkeypatch.setattr(api, "tenant_audit", audit)
    monkeypatch.setattr(api, "authenticate_api_key", lambda *_args, **_kwargs: principal)

    with TestClient(api.app) as client:
        response = client.get(
            "/v1/tenant/connectors/ai-lounge",
            headers={
                "Authorization": "Bearer test-token",
                "X-OMNIS-Tenant": principal.tenant_id,
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == "ai-lounge"
    assert payload["omnis_proxy"]["enabled"] is False
    assert any(event[0] == "tenant.connector.metadata.read" for event in audit.events)
    assert all("token" not in str(event[1]).lower() for event in audit.events)
