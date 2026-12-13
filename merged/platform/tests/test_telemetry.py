from omnis.telemetry import datadog_otlp_settings


def test_datadog_tracing_is_disabled_without_api_key():
    assert datadog_otlp_settings({}) is None


def test_datadog_otlp_defaults_to_site_and_never_returns_key_in_endpoint():
    endpoint, headers = datadog_otlp_settings({
        "DD_API_KEY": "test-secret",
        "DD_SITE": "datadoghq.eu",
    })
    assert endpoint == "https://otlp.datadoghq.eu/v1/traces"
    assert headers == {"dd-api-key": "test-secret", "compute_stats": "true"}
    assert "test-secret" not in endpoint


def test_custom_otlp_endpoint_must_use_https():
    import pytest

    with pytest.raises(ValueError, match="HTTPS"):
        datadog_otlp_settings({
            "DD_API_KEY": "test-secret",
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://collector.example/v1/traces",
        })


def test_datadog_site_rejects_url_or_path():
    import pytest

    with pytest.raises(ValueError, match="DD_SITE"):
        datadog_otlp_settings({
            "DD_API_KEY": "test-secret",
            "DD_SITE": "https://datadoghq.com",
        })


def test_request_url_span_attributes_are_path_only():
    from omnis.telemetry import _redact_request_url_attributes

    class Span:
        def __init__(self):
            self.attributes = {}
        def is_recording(self):
            return True
        def set_attribute(self, key, value):
            self.attributes[key] = value

    span = Span()
    scope = {
        "path": "/v1/tenant/credentials",
        "query_string": b"token=secret&api_key=private&search=private",
        "scheme": "https",
        "server": ("omnis.example.test", 443),
    }
    _redact_request_url_attributes(span, scope)

    assert span.attributes["http.target"] == "/v1/tenant/credentials"
    assert span.attributes["http.url"] == "https://omnis.example.test/v1/tenant/credentials"
    assert span.attributes["url.full"] == "https://omnis.example.test/v1/tenant/credentials"
    assert span.attributes["url.query"] == ""
    assert "secret" not in repr(span.attributes)
    assert "private" not in repr(span.attributes)


def test_request_url_redaction_skips_non_recording_span():
    from omnis.telemetry import _redact_request_url_attributes

    class Span:
        def is_recording(self):
            return False
        def set_attribute(self, *_args):
            raise AssertionError("non-recording span must not be mutated")

    _redact_request_url_attributes(
        Span(),
        {"path": "/health", "query_string": b"token=secret", "scheme": "https"},
    )
