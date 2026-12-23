"""Regression tests for the fail-closed CodeGenie execution policy."""

import ast
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[1] / "core_infrastructure.py"


def test_safe_execute_is_fail_closed_and_does_not_spawn_processes():
    module = ast.parse(SOURCE.read_text(encoding="utf-8"))
    security_manager = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == "EnhancedSecurityManager"
    )
    method = next(
        node for node in security_manager.body
        if isinstance(node, ast.FunctionDef) and node.name == "safe_execute"
    )

    calls = [
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]
    assert "run" not in calls
    assert "Popen" not in calls
    assert "system" not in calls
    assert "exec" not in calls
    source = ast.get_source_segment(SOURCE.read_text(encoding="utf-8"), method)
    assert "Code execution is disabled" in source
    assert "isolated" in source

def test_streamlit_entrypoint_is_valid_python():
    entrypoint = Path(__file__).resolve().parents[1] / "main_app.py"
    ast.parse(entrypoint.read_text(encoding="utf-8"))

def test_streamlit_ui_does_not_advertise_code_execution():
    entrypoint = Path(__file__).resolve().parents[1] / "main_app.py"
    source = entrypoint.read_text(encoding="utf-8")
    assert "Code execution is disabled" in source
    assert "Check execution status" in source
    assert "Run Code" not in source
    assert "safe sandbox environment" not in source
