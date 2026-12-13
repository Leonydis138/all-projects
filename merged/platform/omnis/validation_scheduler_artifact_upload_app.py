"""Dedicated ASGI service for scheduler-only prepared-attempt artifact uploads."""
from .validation_scheduler_artifact_runtime import (
    build_scheduler_artifact_upload_router_from_env,
)
from .validation_worker_service_app import create_worker_service_app

app = create_worker_service_app(
    service_name="scheduler artifact upload",
    router_builder=build_scheduler_artifact_upload_router_from_env,
)
