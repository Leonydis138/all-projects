"""Opt-in, direct-to-Datadog OTLP tracing for the OMNIS FastAPI API."""
from __future__ import annotations

import os
from collections.abc import Mapping
from urllib.parse import urlsplit


_TRUTHY = frozenset({"1", "true", "yes", "on"})
_ALLOWED_SITES = frozenset({
    "datadoghq.com", "us3.datadoghq.com", "us5.datadoghq.com",
    "datadoghq.eu", "ap1.datadoghq.com", "ap2.datadoghq.com",
    "ddog-gov.com", "us1-fed.ddog-gov.com",
})


def sanitize_request_span(span, _scope) -> None:
    """Remove raw URL/path data; the instrumentation's templated http.route remains."""
    # The ASGI hook runs before routing, so scope["path"] may contain tenant or
    # resource identifiers. Keep URL fields constant and rely on http.route for
    # the framework-generated route template (for example, /items/{item_id}).
    for attribute in ("url.path", "url.full", "http.url", "http.target"):
        span.set_attribute(attribute, "/")
    span.set_attribute("url.query", "")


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
    if site not in _ALLOWED_SITES:
        raise RuntimeError("DD_SITE must be a supported Datadog site hostname")
    endpoint = str(
        settings.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", f"https://otlp.{site}/v1/traces")
    ).strip()
    parsed = urlsplit(endpoint)
    expected_host = f"otlp.{site}"
    if (
        parsed.scheme != "https"
        or parsed.netloc.lower() != expected_host
        or parsed.path != "/v1/traces"
        or parsed.query
        or parsed.fragment
    ):
        raise RuntimeError("Datadog OTLP trace endpoint must use the configured Datadog site and /v1/traces over HTTPS")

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

    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=provider,
        server_request_hook=sanitize_request_span,
        excluded_urls="/health",
    )
    app.add_event_handler("shutdown", provider.shutdown)
    return True
