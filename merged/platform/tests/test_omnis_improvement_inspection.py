"""Regression tests for untrusted titles in OMNIS inspection reports."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[3] / "scripts/ci/omnis_improvement_inspection.py"
SPEC = importlib.util.spec_from_file_location("omnis_improvement_inspection", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("alpha\r\nbeta\tgamma", "alpha beta gamma"),
        ("alpha\x00beta\x7f\x9bgamma", "alphabetagamma"),
        ("left\u202eright\u2066hidden\u2069", "leftrighthidden"),
    ],
)
def test_safe_title_removes_control_and_bidi_characters(value, expected):
    result = MODULE.safe_title(value)
    assert result == expected
    assert "\x1b" not in result
    assert all(ord(character) >= 32 and ord(character) != 127 for character in result)


def test_safe_title_normalizes_ansi_escape_controls():
    result = MODULE.safe_title("\x1b[31mcritical\x1b[0m")
    assert result == "[31mcritical[0m"
    assert "\x1b" not in result


def test_safe_title_bounds_untrusted_text():
    assert MODULE.safe_title("x" * 200) == "x" * 160


def test_markdown_title_escapes_sanitized_markdown_syntax():
    assert MODULE.markdown_title("issue [bad] *title*") == (
        r"issue \[bad\] \*title\*"
    )

REPO_ROOT = SCRIPT.parents[2]
CIRCLECI_CONFIG = REPO_ROOT / ".circleci" / "config.yml"


def test_inspection_failure_log_is_in_artifacts_before_failure_enforcement():
    config = CIRCLECI_CONFIG.read_text(encoding="utf-8")
    start = config.index("  omnis-improvement-inspection:")
    end = config.find("\\n  omnis-digitalocean-worker-acceptance:", start)
    job = config[start:end if end >= 0 else None]

    assert "inspection_log=/tmp/omnis-improvement-inspection/inspection.log" in job
    assert (
        'python scripts/ci/omnis_improvement_inspection.py '
        '>"$inspection_log" 2>&1'
    ) in job
    assert 'cat "$inspection_log"' in job
    assert '"output_log": "inspection.log"' in job
    assert '"output_log_present": Path(' in job

    manifest = job.index("Build inspection artifact manifest")
    artifact_upload = job.index("store_artifacts:")
    enforcement = job.index("Enforce inspection success after evidence upload")
    assert manifest < artifact_upload < enforcement
    assert "path: /tmp/omnis-improvement-inspection" in job
    assert "destination: omnis-improvement-inspection" in job
