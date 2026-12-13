"""Optional, privacy-conscious OpenTelemetry tracing for Datadog OTLP intake."""
from __future__ import annotations

import logging
import os
import re
from typing import Mapping
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)


def datadog_otlp_settings(environ: Mapping[str, str] | None = None) -> tuple[str, dict[str, str]] | None:
    """Return a secure Datadog OTLP trace endpoint and headers, or None when disabled."""
    env = os.environ if environ is None else environ
    api_key = env.get("DD_API_KEY", "").strip()
    if not api_key:
        return None

    site = env.get("DD_SITE", "datadoghq.com").strip().lower()
    if not re.fullmatch(r"[a-z0-9.-]+", site) or ".." in site:
        raise ValueError("DD_SITE must be a Datadog site hostname, without a scheme")

    endpoint = env.get(
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
        f"https://otlp.{site}/v1/traces",
    ).strip()
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Datadog OTLP trace endpoint must be an HTTPS URL without credentials, query, or fragment")

    return endpoint, {"dd-api-key": api_key, "compute_stats": "true"}


def _redact_request_url_attributes(span, scope: dict) -> None:
    """Remove query-string values from server span URL attributes.

    ASGI instrumentation creates the span before invoking this hook. Replace
    query-bearing semantic-convention attributes before the span is exported;
    retain only the request path and non-sensitive origin.
    """
    if span is None or not span.is_recording():
        return

    path = str(scope.get("path") or "/")
    scheme = str(scope.get("scheme") or "https")
    server = scope.get("server")
    host = str(server[0]) if server and server[0] else ""
    safe_url = f"{scheme}://{host}{path}" if host else path

    span.set_attribute("http.target", path)
    span.set_attribute("http.url", safe_url)
    span.set_attribute("url.full", safe_url)
    span.set_attribute("url.query", "")


def configure_telemetry(app, environ: Mapping[str, str] | None = None) -> bool:
    """Instrument FastAPI only when a Datadog API key is configured.

    Telemetry initialization is deliberately fail-open: a Datadog outage or
    invalid telemetry setting must never prevent the API from starting.
    Request bodies and authorization headers are not captured.
    """
    env = os.environ if environ is None else environ
    try:
        settings = datadog_otlp_settings(env)
        if settings is None:
            logger.info("Datadog OTLP tracing is disabled (DD_API_KEY is not configured)")
            return False

        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        endpoint, headers = settings
        service_name = env.get("OTEL_SERVICE_NAME", "omnis-api").strip() or "omnis-api"
        attributes = {
            "service.name": service_name,
            "service.version": env.get("DD_VERSION", "unknown"),
        }
        environment = env.get("DD_ENV", "").strip()
        if environment:
            attributes["deployment.environment"] = environment
            attributes["deployment.environment.name"] = environment

        provider = TracerProvider(resource=Resource.create(attributes))
        exporter = OTLPSpanExporter(endpoint=endpoint, headers=headers, timeout=5)
        provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        FastAPIInstrumentor.instrument_app(
            app,
            tracer_provider=provider,
            excluded_urls=r"/health",
            server_request_hook=_redact_request_url_attributes,
        )
        logger.info("Datadog OTLP tracing enabled for service %s", service_name)
        return True
    except Exception as exc:  # Observability must not become an availability dependency.
        logger.warning("Datadog OTLP tracing could not be initialized (%s)", type(exc).__name__)
        return False
