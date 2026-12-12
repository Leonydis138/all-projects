"""Dedicated ASGI service for CircleCI OIDC attempt credential exchange."""
from .circleci_credential_exchange_runtime import build_circleci_credential_exchange_router_from_env
from .validation_worker_service_app import create_worker_service_app

app = create_worker_service_app(
    service_name="CircleCI credential exchange",
    router_builder=build_circleci_credential_exchange_router_from_env,
)
