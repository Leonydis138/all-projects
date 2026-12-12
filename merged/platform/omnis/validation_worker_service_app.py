"""Shared health-gated ASGI entry point for isolated OMNIS worker services."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse


def create_worker_service_app(
    *,
    service_name: str,
    router_builder: Callable[[], Any | None],
) -> FastAPI:
    """Mount one isolated worker router, or report unhealthy while unconfigured.

    Each service is deployed as a separate process with only its own database
    identity and signing material. A missing feature configuration never
    produces a healthy, empty service.
    """
    if not isinstance(service_name, str) or not service_name or len(service_name) > 80:
        raise ValueError("service_name is invalid")
    if not callable(router_builder):
        raise ValueError("router_builder must be callable")

    app = FastAPI(title=f"OMNIS {service_name}", docs_url=None, redoc_url=None, openapi_url=None)
    router = router_builder()
    if router is None:
        @app.get("/health")
        def unconfigured_health():
            return JSONResponse(
                status_code=503,
                content={"status": "not_configured", "service": service_name},
            )
        return app

    app.include_router(router, prefix="/v1")

    @app.get("/health")
    def configured_health():
        return {"status": "ok", "service": service_name}

    return app
