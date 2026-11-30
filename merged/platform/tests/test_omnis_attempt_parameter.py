from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[3] / "scripts/ci/validate_omnis_attempt_parameter.py"
SPEC = importlib.util.spec_from_file_location("omnis_attempt_parameter", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


def test_acceptance_disabled_by_default_and_rejects_orphan_attempt():
    assert MODULE.validate(enabled="false", attempt_id="") is None
    with pytest.raises(ValueError, match="must be empty"):
        MODULE.validate(enabled="false", attempt_id="12345678-1234-4234-8234-123456789abc")


def test_opt_in_requires_canonical_lowercase_uuid():
    value = "12345678-1234-4234-8234-123456789abc"
    assert MODULE.validate(enabled="true", attempt_id=value) == value
    for invalid in ("", value.upper(), "12345678123442348234123456789abc", "00000000-0000-0000-0000-000000000000"):
        with pytest.raises(ValueError):
            MODULE.validate(enabled="true", attempt_id=invalid)


def test_invalid_boolean_is_rejected():
    with pytest.raises(ValueError, match="true or false"):
        MODULE.validate(enabled="yes", attempt_id="")
