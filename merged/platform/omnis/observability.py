"""Opt-in Datadog APM bootstrap for the OMNIS API process.

The tracer is intentionally disabled by default. When enabled, ddtrace's
supported auto-instrumentation patches FastAPI and supported outbound clients.
No request bodies, authorization headers, or tenant identifiers are added here.
"""
from __future__ import annotations

import importlib
import os
from collections.abc import Callable, Mapping

_TRUTHY = frozenset({"1", "true", "yes", "on"})


def configure_tracing(
    environ: Mapping[str, str] | None = None,
    importer: Callable[[str], object] = importlib.import_module,
) -> bool:
    """Enable ddtrace auto-instrumentation only after an explicit opt-in.

    Set DD_TRACE_ENABLED=true and configure a reachable Datadog Agent through
    DD_TRACE_AGENT_URL (or the standard DD_AGENT_HOST/DD_TRACE_AGENT_PORT).
    """
    settings = os.environ if environ is None else environ
    enabled = str(settings.get("DD_TRACE_ENABLED", "")).strip().lower() in _TRUTHY
    if not enabled:
        return False

    try:
        importer("ddtrace.auto")
    except ImportError as exc:
        # An enabled but unavailable tracer must be visible as a startup failure;
        # silently running without the requested production telemetry is unsafe.
        raise RuntimeError(
            "DD_TRACE_ENABLED is true but the ddtrace package is unavailable"
        ) from exc
    return True
