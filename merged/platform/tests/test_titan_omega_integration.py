from pathlib import Path

from omnis import catalog, config


def test_titan_omega_is_registered_as_a_maintained_static_project():
    project = config.REPOSITORY_ROOT / "apps" / "web" / "titan-omega"
    assert config.STATIC_SITES["titan-omega"] == project
    assert (project / "index.html").is_file()
    assert (project / "README.md").is_file()


def test_titan_omega_is_exposed_by_the_omnis_static_gateway():
    from omnis.api import app

    mounts = {route.name: route.path for route in app.routes if hasattr(route, "path")}
    assert mounts["titan-omega"] == "/sites/titan-omega"


def test_omnis_catalog_merges_maintained_root_projects_without_fake_metrics():
    catalog.load.cache_clear()
    payload = catalog.load()
    titan = next(item for item in payload["projects"] if item["path"] == "apps/web/titan-omega")
    assert titan["kind"] == "static"
    assert titan["platform_features"] == [
        "served at /sites/titan-omega",
        "local-first browser workspace; no account sync or remote code execution",
    ]
    assert "files" not in titan
    assert "bytes" not in titan


def test_integrated_code_editor_does_not_execute_source_in_page_origin():
    html = (config.REPOSITORY_ROOT / "apps" / "web" / "titan-omega" / "index.html").read_text(
        encoding="utf-8"
    )
    assert "new Function(codeToRun)" not in html
    assert "Execution disabled" in html
    assert html.count("function safeMarkdownUrl(raw, image = false)") == 2
    assert "href=\'$2\'" not in html
