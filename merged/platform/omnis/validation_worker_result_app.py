"""Dedicated ASGI service for signed validation result collection."""
from .validation_worker_runtime import build_worker_result_router_from_env
from .validation_worker_service_app import create_worker_service_app

app = create_worker_service_app(
    service_name="validation result collector",
    router_builder=build_worker_result_router_from_env,
)
