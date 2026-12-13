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
