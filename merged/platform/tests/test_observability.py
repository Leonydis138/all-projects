from omnis.observability import configure_tracing


def test_datadog_tracing_is_disabled_by_default():
    imported = []
    assert configure_tracing({}, imported.append) is False
    assert imported == []


def test_datadog_tracing_requires_explicit_opt_in():
    imported = []
    assert configure_tracing({"DD_TRACE_ENABLED": "false"}, imported.append) is False
    assert imported == []


def test_datadog_tracing_imports_auto_instrumentation_when_enabled():
    imported = []
    assert configure_tracing(
        {"DD_TRACE_ENABLED": "true"},
        lambda name: imported.append(name),
    ) is True
    assert imported == ["ddtrace.auto"]


def test_datadog_tracing_accepts_case_insensitive_true_values():
    imported = []
    assert configure_tracing({"DD_TRACE_ENABLED": "ON"}, imported.append) is True
    assert imported == ["ddtrace.auto"]


def test_datadog_tracing_fails_startup_if_tracer_is_missing():
    def missing(_name):
        raise ImportError("missing package")

    try:
        configure_tracing({"DD_TRACE_ENABLED": "true"}, missing)
    except RuntimeError as exc:
        assert "DD_TRACE_ENABLED" in str(exc)
    else:
        raise AssertionError("enabled tracing must not silently fail open")
