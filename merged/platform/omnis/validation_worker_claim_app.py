"""Dedicated ASGI service for generic validation worker claims."""
from .validation_worker_runtime import build_worker_claim_router_from_env
from .validation_worker_service_app import create_worker_service_app

app = create_worker_service_app(
    service_name="validation worker claim",
    router_builder=build_worker_claim_router_from_env,
)
