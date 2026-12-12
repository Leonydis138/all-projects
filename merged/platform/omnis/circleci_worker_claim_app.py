"""Dedicated ASGI service for attempt-only CircleCI worker claims."""
from .validation_worker_runtime import build_circleci_worker_claim_router_from_env
from .validation_worker_service_app import create_worker_service_app

app = create_worker_service_app(
    service_name="CircleCI worker claim",
    router_builder=build_circleci_worker_claim_router_from_env,
)
