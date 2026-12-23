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

def test_generated_calculator_uses_ast_allowlist_not_eval():
    agent = Path(__file__).resolve().parents[1] / "autonomous_agent.py"
    source = agent.read_text(encoding="utf-8")
    ast.parse(source)
    assert "eval(" not in source
    assert 'ast.parse(expression, mode="eval")' in source
    assert "_MATH_FUNCTIONS" in source
    tree = ast.parse(source)
    calculator_snippets = [
        node.value.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Return)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        and "def calculate(expression):" in node.value.value
    ]
    assert len(calculator_snippets) == 1
    ast.parse(calculator_snippets[0])
    assert "eval(" not in calculator_snippets[0]


def test_external_research_egress_is_opt_in():
    infrastructure = Path(__file__).resolve().parents[1] / "core_infrastructure.py"
    source = infrastructure.read_text(encoding="utf-8")
    assert 'os.getenv("CODEGENIE_RESEARCH_EGRESS_ENABLED", "").lower() != "true"' in source
    assert "import subprocess" not in source
