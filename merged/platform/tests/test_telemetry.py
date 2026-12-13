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

    with pytest.raises(ValueError, match="Datadog site's HTTPS"):
        datadog_otlp_settings({
            "DD_API_KEY": "test-secret",
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://otlp.datadoghq.com/v1/traces",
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


def test_datadog_site_rejects_untrusted_hostname_before_returning_api_key():
    import pytest

    with pytest.raises(ValueError, match="supported Datadog site"):
        datadog_otlp_settings({
            "DD_API_KEY": "test-secret",
            "DD_SITE": "collector.attacker.example",
        })


def test_custom_endpoint_cannot_exfiltrate_datadog_api_key_to_other_https_host():
    import pytest

    with pytest.raises(ValueError, match="configured Datadog site's HTTPS"):
        datadog_otlp_settings({
            "DD_API_KEY": "test-secret",
            "DD_SITE": "datadoghq.com",
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "https://collector.attacker.example/v1/traces",
        })


def test_custom_endpoint_rejects_port_credentials_and_query_string():
    import pytest

    for endpoint in (
        "https://otlp.datadoghq.com:8443/v1/traces",
        "https://user:pass@otlp.datadoghq.com/v1/traces",
        "https://otlp.datadoghq.com/v1/traces?forward=1",
    ):
        with pytest.raises(ValueError):
            datadog_otlp_settings({
                "DD_API_KEY": "test-secret",
                "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": endpoint,
            })


def test_fastapi_instrumentation_exports_path_only_url_attributes():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )
    from opentelemetry.trace import SpanKind

    from omnis.telemetry import _redact_request_url_attributes

    exporter = InMemorySpanExporter()
    provider = TracerProvider(
        resource=Resource.create({"service.name": "omnis-telemetry-test"})
    )
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    app = FastAPI()

    @app.get("/v1/test")
    def test_route():
        return {"ok": True}

    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=provider,
        server_request_hook=_redact_request_url_attributes,
    )
    try:
        with TestClient(app) as client:
            response = client.get(
                "/v1/test?token=secret-token&api_key=private-key&search=private-query"
            )
        assert response.status_code == 200

        server_spans = [
            span for span in exporter.get_finished_spans()
            if span.kind == SpanKind.SERVER
        ]
        assert len(server_spans) == 1
        attributes = server_spans[0].attributes
        assert attributes["http.target"] == "/v1/test"
        assert attributes["http.url"] == "http://testserver/v1/test"
        assert attributes["url.full"] == "http://testserver/v1/test"
        assert attributes["url.query"] == ""
        rendered = repr(attributes)
        assert "secret-token" not in rendered
        assert "private-key" not in rendered
        assert "private-query" not in rendered
    finally:
        FastAPIInstrumentor.uninstrument_app(app)
        provider.shutdown()
