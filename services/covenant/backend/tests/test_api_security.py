import pytest
from fastapi.testclient import TestClient

from covenant.api.main import app


client = TestClient(app)


def test_privileged_endpoints_fail_closed_without_configured_token(monkeypatch):
    monkeypatch.delenv("COVENANT_API_TOKEN", raising=False)

    response = client.get("/api/v1/metrics")

    assert response.status_code == 503
    assert response.json()["detail"] == "COVENANT API authentication is not configured."


def test_privileged_endpoints_reject_missing_or_invalid_bearer(monkeypatch):
    monkeypatch.setenv("COVENANT_API_TOKEN", "test-service-token-0123456789abcdef")

    missing = client.get("/api/v1/metrics")
    invalid = client.get(
        "/api/v1/metrics",
        headers={"Authorization": "Bearer incorrect-token"},
    )

    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"


def test_privileged_endpoint_accepts_configured_bearer(monkeypatch):
    monkeypatch.setenv("COVENANT_API_TOKEN", "test-service-token-0123456789abcdef")

    response = client.get(
        "/api/v1/metrics",
        headers={"Authorization": "Bearer test-service-token-0123456789abcdef"},
    )

    assert response.status_code == 200
    assert "total_evaluations" in response.json()


def test_health_remains_available_without_authentication(monkeypatch):
    monkeypatch.delenv("COVENANT_API_TOKEN", raising=False)

    response = client.get("/health")

    assert response.status_code == 200

def test_short_token_fails_closed(monkeypatch):
    monkeypatch.setenv("COVENANT_API_TOKEN", "too-short")
    response = client.get("/api/v1/metrics")
    assert response.status_code == 503


def test_cors_requires_exact_origins(monkeypatch):
    from covenant.api.main import configured_cors_origins

    monkeypatch.setenv("COVENANT_CORS_ORIGINS", "https://atlas.example.com,https://admin.example.com")
    assert configured_cors_origins() == ["https://admin.example.com", "https://atlas.example.com"]

    monkeypatch.setenv("COVENANT_CORS_ORIGINS", "*")
    with pytest.raises(RuntimeError, match="exact HTTP"):
        configured_cors_origins()
