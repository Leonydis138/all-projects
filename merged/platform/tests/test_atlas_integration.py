import pytest
from fastapi.testclient import TestClient

from omnis import api, config


class _Audit:
    def record(self, *_args, **_kwargs):
        return None


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "API_TOKEN", "atlas-test-token")
    monkeypatch.setattr(config, "DATABASE_URL", "")
    monkeypatch.setattr(api, "audit", _Audit())
    api._health_cache["checked_at"] = 0.0
    api._health_cache["response"] = None
    return TestClient(api.app, headers={"Authorization": "Bearer atlas-test-token"})


def test_atlas_status_requires_omnis_auth(monkeypatch):
    monkeypatch.setattr(config, "API_TOKEN", "atlas-test-token")
    monkeypatch.setattr(api, "audit", _Audit())
    response = TestClient(api.app).get("/v1/integrations/atlas/status")
    assert response.status_code == 401


def test_atlas_status_reports_unconfigured_without_claiming_reachability(monkeypatch, client):
    monkeypatch.delenv("ATLAS_PUBLIC_URL", raising=False)
    response = client.get("/v1/integrations/atlas/status")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "not_configured"
    assert body["reachable"] is False
    assert body["authenticated"] is False


@pytest.mark.parametrize("url", [
    "http://atlas.example.com",
    "https://user:pass@atlas.example.com",
    "https://atlas.example.com/path",
    "https://atlas.example.com?token=secret",
    "https://atlas.example.com#fragment",
    "https://atlas.example.com:",
])
def test_atlas_status_rejects_non_origin_or_non_https_urls(monkeypatch, client, url):
    monkeypatch.setenv("ATLAS_PUBLIC_URL", url)
    response = client.get("/v1/integrations/atlas/status")
    assert response.status_code == 503


def test_atlas_status_normalizes_https_origin_and_does_not_probe(monkeypatch, client):
    monkeypatch.setenv("ATLAS_PUBLIC_URL", "https://Atlas.Example.com:443/")
    response = client.get("/v1/integrations/atlas/status")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "endpoint_configured_unverified"
    assert body["origin"] == "https://atlas.example.com"
    assert body["reachable"] is False
    assert body["authenticated"] is False
