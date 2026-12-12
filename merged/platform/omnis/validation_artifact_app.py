"""Dedicated ASGI service for private validation artifact transfer."""
from .validation_artifact_runtime import build_artifact_transfer_router_from_env
from .validation_worker_service_app import create_worker_service_app

app = create_worker_service_app(
    service_name="validation artifact transfer",
    router_builder=build_artifact_transfer_router_from_env,
)
