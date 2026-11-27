import hashlib

import pytest

from omnis.code_intelligence import CodeAnalysisError, analyze_source


def test_python_findings_are_deterministic_and_source_is_not_changed():
    source = "import subprocess\nsubprocess.run(user_input, shell=True)\n"
    first = analyze_source(source, "src/worker.py", "py")
    second = analyze_source(source, "src/worker.py", "python")
    assert first == second
    assert first["source_sha256"] == hashlib.sha256(source.encode()).hexdigest()
    assert first["source_executed"] is False
    assert first["source_modified"] is False
    assert first["scores"] is None
    assert any(item["rule_id"] == "PYSEC003" for item in first["findings"])


def test_python_syntax_errors_are_reported_without_execution():
    result = analyze_source("def broken(:\n    pass\n", "broken.py", "python")
    assert result["findings"][0]["rule_id"] == "PY0001"
    assert result["source_executed"] is False


def test_javascript_xss_and_dynamic_eval_findings():
    result = analyze_source("node.innerHTML = input;\neval(input);\n", "app.js", "javascript")
    rules = {finding["rule_id"] for finding in result["findings"]}
    assert {"JSSEC001", "JSSEC002"} <= rules


@pytest.mark.parametrize("filename", ["/etc/passwd", "../secret.py", "src/../../secret.py", r"src\\..\\secret.py", "C:/secret.py", "bad\x00.py"])
def test_unsafe_filename_is_rejected(filename):
    with pytest.raises(CodeAnalysisError):
        analyze_source("print('safe')", filename, "python")


def test_source_size_and_language_are_bounded():
    with pytest.raises(CodeAnalysisError, match="byte analysis limit"):
        analyze_source("x" * 65537, "large.py", "python")
    with pytest.raises(CodeAnalysisError, match="unsupported language"):
        analyze_source("x", "x.unknown", "unknown")


def test_secret_detection_does_not_echo_secret_value():
    secret = "password = 'this-is-a-long-secret-value'"
    result = analyze_source(secret, "settings.py", "python")
    assert result["findings"][0]["rule_id"] == "GENSEC001"
    assert "this-is-a-long-secret-value" not in str(result["findings"])
