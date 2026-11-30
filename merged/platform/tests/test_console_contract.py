"""Static contract tests for the OMNIS browser operator console."""
from pathlib import Path
import re

PLATFORM = Path(__file__).resolve().parents[1]
CONSOLE = PLATFORM / "omnis" / "static" / "console.html"


def test_console_script_has_no_missing_static_element_references():
    html = CONSOLE.read_text(encoding="utf-8")
    ids = set(re.findall(r'\bid="([^"]+)"', html))
    script = "\n".join(re.findall(r"<script>([\s\S]*?)</script>", html, re.IGNORECASE))
    references = set(re.findall(r"\$\(['\"]([^'\"]+)['\"]\)", script))
    assert references <= ids, f"missing console elements: {sorted(references - ids)}"


def test_console_does_not_persist_credentials_or_inject_remote_html():
    html = CONSOLE.read_text(encoding="utf-8")
    assert "localStorage" not in html
    assert "sessionStorage" not in html
    assert "innerHTML" not in html
    assert "textContent" in html
    assert "credentials:'omit'" in html
    assert "redirect:'error'" in html


def test_console_exposes_only_implemented_operator_routes():
    html = CONSOLE.read_text(encoding="utf-8")
    for marker in (
        "Project inventory", "AI workspace", "Engineering jobs", "COVENANT",
        "Internet & evidence", "Audit & integrity",
        "/v1/catalog", "/v1/assistant", "/v1/govern",
        "/v1/decide", "/v1/source/fetch", "/v1/evidence/verify",
        "/v1/tenant/engineering/jobs", "/v1/identity/me",
    ):
        assert marker in html


def test_command_ui_is_bundled_and_served_by_the_api():
    command_ui = PLATFORM / "omnis" / "static" / "omnis-command.html"
    api_source = (PLATFORM / "omnis" / "api.py").read_text(encoding="utf-8")
    assert command_ui.is_file()
    assert '"/sites/omnis-command/"' in api_source
    assert 'STATIC / "omnis-command.html"' in api_source


def test_command_ui_does_not_persist_credentials_or_inject_remote_html():
    command_ui = (PLATFORM / "omnis" / "static" / "omnis-command.html").read_text(encoding="utf-8")
    assert "localStorage" not in command_ui
    assert "sessionStorage" not in command_ui
    assert "innerHTML" not in command_ui
    assert "textContent" in command_ui
