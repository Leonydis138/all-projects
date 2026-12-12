from omnis.observability import configure_tracing, sanitize_request_span


def test_datadog_tracing_is_disabled_by_default():
    assert configure_tracing(object(), {}) is False


def test_datadog_tracing_is_disabled_for_false_values():
    assert configure_tracing(object(), {"DD_TRACE_ENABLED": "false"}) is False


def test_datadog_tracing_requires_api_key_when_enabled():
    try:
        configure_tracing(object(), {"DD_TRACE_ENABLED": "true"})
    except RuntimeError as exc:
        assert "DD_API_KEY" in str(exc)
    else:
        raise AssertionError("enabled tracing without an API key must fail")


def test_datadog_tracing_rejects_invalid_site_before_importing_sdk():
    try:
        configure_tracing(
            object(),
            {"DD_TRACE_ENABLED": "true", "DD_API_KEY": "not-a-real-key", "DD_SITE": "https://evil.invalid"},
        )
    except RuntimeError as exc:
        assert "DD_SITE" in str(exc)
    else:
        raise AssertionError("invalid Datadog site must fail")


def test_datadog_tracing_rejects_non_https_endpoint_before_importing_sdk():
    try:
        configure_tracing(
            object(),
            {
                "DD_TRACE_ENABLED": "true",
                "DD_API_KEY": "not-a-real-key",
                "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://localhost:4318/v1/traces",
            },
        )
    except RuntimeError as exc:
        assert "HTTPS" in str(exc)
    else:
        raise AssertionError("non-HTTPS trace export must fail")


def test_datadog_tracing_rejects_https_endpoint_outside_configured_site():
    try:
        configure_tracing(
            object(),
            {
                "DD_TRACE_ENABLED": "true",
                "DD_API_KEY": "not-a-real-key",
                "DD_SITE": "datadoghq.com",
                "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "https://collector.attacker.invalid/v1/traces",
            },
        )
    except RuntimeError as exc:
        assert "configured Datadog site" in str(exc)
    else:
        raise AssertionError("trace API key must never be sent to a non-Datadog host")


def test_request_span_sanitizer_does_not_export_raw_paths_or_query_values():
    class RecordingSpan:
        def __init__(self):
            self.attributes = {}

        def set_attribute(self, name, value):
            self.attributes[name] = value

    span = RecordingSpan()
    sanitize_request_span(
        span,
        {"path": "/tenants/private-tenant-123/evidence?token=secret"},
    )

    assert span.attributes == {
        "url.path": "/",
        "url.full": "/",
        "http.url": "/",
        "http.target": "/",
        "url.query": "",
    }
