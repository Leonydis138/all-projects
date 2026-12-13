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
