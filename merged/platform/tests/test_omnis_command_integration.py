from pathlib import Path

from omnis import catalog, config


def test_omnis_command_is_registered_as_a_maintained_static_project():
    project = config.REPOSITORY_ROOT / "apps" / "web" / "omnis-command"
    assert config.STATIC_SITES["omnis-command"] == project
    assert (project / "index.html").is_file()
    assert (project / "README.md").is_file()


def test_omnis_command_is_exposed_by_the_static_gateway():
    from omnis.api import app

    mounts = {route.name: route.path for route in app.routes if hasattr(route, "path")}
    assert mounts["omnis-command"] == "/sites/omnis-command"


def test_omnis_command_appears_in_live_catalog_without_invented_metrics():
    catalog.load.cache_clear()
    payload = catalog.load()
    command = next(item for item in payload["projects"] if item["path"] == "apps/web/omnis-command")
    assert command["kind"] == "static"
    assert command["platform_features"] == [
        "served at /sites/omnis-command",
        "responsive operator UI for live catalog, tenant engineering proposals, governance, and evidence inspection",
    ]
    assert "files" not in command
    assert "bytes" not in command


def test_omnis_command_uses_live_api_and_tenant_permission_boundaries():
    html = (config.REPOSITORY_ROOT / "apps" / "web" / "omnis-command" / "index.html").read_text(
        encoding="utf-8"
    )
    for endpoint in (
        "/health",
        "/v1/catalog",
        "/v1/identity/me",
        "/v1/tenant/engineering/jobs",
        "/v1/tenant/code-analysis",
        "/v1/tenant/evidence/verify",
        "/v1/tenant/audit/verify",
        "/v1/tenant/govern",
    ):
        assert endpoint in html
    assert "governance:execute" in html
    assert "engineering:approve" in html
    assert "body.plan.length>40" in html
    assert "maxlength=\"100000\"" in html
    assert "maxlength=\"1000\"" in html
    assert "credentials:'omit'" in html
    assert "redirect:'error'" in html
    for permission in ("engineering:read", "engineering:propose", "evidence:read", "audit:read", "tenant:manage", "usage:read", "governance:execute"):
        assert f'data-permission="{permission}"' in html
    # Approve buttons are rendered per job only for principals holding engineering:approve.
    assert "state.permissions.includes('engineering:approve')" in html
    assert 'data-permissions="engineering:propose,governance:execute"' in html
    assert "syncPermissionControls" in html
    assert "state.permissions=[];state.identity=null;state.jobs=[];clearAnalysisDraft();syncPermissionControls()" in html
    assert "clearTenant();setStatus('tenantIdentity','Tenant connection failed:" in html
    assert "new TextEncoder().encode(code).length" in html
    assert "source_executed!==false" in html
    assert "source_modified!==false" in html


def test_omnis_command_does_not_persist_credentials_or_inject_user_html():
    html = (config.REPOSITORY_ROOT / "apps" / "web" / "omnis-command" / "index.html").read_text(
        encoding="utf-8"
    )
    assert "localStorage" not in html
    assert "sessionStorage" not in html
    assert "document.cookie" not in html
    assert "innerHTML" not in html
    assert "textContent" in html
    assert "window.location" not in html
