"""Opt-in, direct-to-Datadog OTLP tracing for the OMNIS FastAPI API."""
from __future__ import annotations

import importlib
import os
import re
from collections.abc import Mapping
from urllib.parse import urlsplit


_TRUTHY = frozenset({"1", "true", "yes", "on"})


def configure_tracing(app, environ: Mapping[str, str] | None = None) -> bool:
    """Instrument inbound FastAPI requests and export traces over OTLP/HTTP.

    Tracing is disabled by default. When enabled, DD_API_KEY is read only from
    the process environment and is sent in the HTTPS dd-api-key header.
    """
    settings = os.environ if environ is None else environ
    if str(settings.get("DD_TRACE_ENABLED", "")).strip().lower() not in _TRUTHY:
        return False

    api_key = str(settings.get("DD_API_KEY", "")).strip()
    if not api_key:
        raise RuntimeError("DD_TRACE_ENABLED requires DD_API_KEY to be configured")

    site = str(settings.get("DD_SITE", "datadoghq.com")).strip().lower()
    if not re.fullmatch(r"[a-z0-9.-]+", site) or site.startswith(".") or site.endswith("."):
        raise RuntimeError("DD_SITE must be a Datadog site hostname such as datadoghq.com")
    endpoint = str(
        settings.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", f"https://otlp.{site}/v1/traces")
    ).strip()
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise RuntimeError("Datadog OTLP trace endpoint must be an HTTPS URL without credentials")

    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError as exc:
        raise RuntimeError(
            "DD_TRACE_ENABLED is true but OpenTelemetry tracing dependencies are unavailable"
        ) from exc

    resource_attributes = {
        "service.name": str(settings.get("DD_SERVICE", "omnis-api")),
        "deployment.environment.name": str(settings.get("DD_ENV", "production")),
    }
    version = str(settings.get("DD_VERSION") or settings.get("RENDER_GIT_COMMIT") or "").strip()
    if version:
        resource_attributes["service.version"] = version[:128]

    provider = TracerProvider(resource=Resource.create(resource_attributes))
    exporter = OTLPSpanExporter(
        endpoint=endpoint,
        headers={"dd-api-key": api_key, "compute_stats": "true"},
        timeout=5,
    )
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)

    def sanitize_request_span(span, scope):
        # Preserve route identity but never export query-string values.
        path = str(scope.get("path") or "/")[:2048]
        span.set_attribute("url.path", path)
        span.set_attribute("url.full", path)
        span.set_attribute("http.url", path)
        span.set_attribute("url.query", "")

    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=provider,
        server_request_hook=sanitize_request_span,
        excluded_urls="/health",
    )
    app.add_event_handler("shutdown", provider.shutdown)
    return True
