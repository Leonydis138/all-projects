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
        ("alpha\\r\\nbeta\\tgamma", "alpha beta gamma"),
        ("alpha\\x00beta\\x7f", "alphabeta"),
        ("left\\u202eright\\u2066hidden\\u2069", "leftrighthidden"),
    ],
)
def test_safe_title_removes_control_and_bidi_characters(value, expected):
    result = MODULE.safe_title(value)
    assert result == expected
    assert "\\x1b" not in result
    assert all(ord(character) >= 32 and ord(character) != 127 for character in result)


def test_safe_title_normalizes_ansi_escape_controls():
    result = MODULE.safe_title("\\x1b[31mcritical\\x1b[0m")
    assert result == "[31mcritical[0m"
    assert "\\x1b" not in result


def test_safe_title_bounds_untrusted_text():
    assert MODULE.safe_title("x" * 200) == "x" * 160


def test_markdown_title_escapes_sanitized_markdown_syntax():
    assert MODULE.markdown_title("issue [bad] *title*") == (
        r"issue \\[bad\\] \\*title\\*"
    )
