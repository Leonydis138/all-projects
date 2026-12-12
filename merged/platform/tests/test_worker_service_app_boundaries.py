from __future__ import annotations

from fastapi import APIRouter
from fastapi.testclient import TestClient

from omnis.validation_worker_service_app import create_worker_service_app


def test_unconfigured_worker_service_is_unhealthy_and_exposes_no_worker_routes():
    app = create_worker_service_app(
        service_name="test worker",
        router_builder=lambda: None,
    )
    response = TestClient(app).get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "not_configured", "service": "test worker"}
    assert {route.path for route in app.routes if getattr(route, "path", None)} == {"/health"}


def test_configured_worker_service_mounts_only_its_router_and_health():
    router = APIRouter()

    @router.post("/internal/claim")
    def claim():
        return {"claimed": True}

    app = create_worker_service_app(
        service_name="test worker",
        router_builder=lambda: router,
    )
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    assert client.get("/health").json() == {"status": "ok", "service": "test worker"}
    response = client.post("/v1/internal/claim")
    assert response.status_code == 200
    assert response.json() == {"claimed": True}


def test_main_omnis_api_does_not_mount_worker_or_artifact_routes():
    from omnis.api import app

    paths = {route.path for route in app.routes if getattr(route, "path", None)}
    forbidden = {
        "/v1/internal/validation/claim",
        "/v1/internal/validation/result",
        "/v1/internal/validation/circleci/credential",
        "/v1/internal/validation/circleci/dispatch/claim",
    }
    assert paths.isdisjoint(forbidden)
    assert not any(path.startswith("/v1/attempts/") for path in paths)
