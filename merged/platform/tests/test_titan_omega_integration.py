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

def test_titan_markdown_renderers_enforce_protocol_and_origin_boundaries():
    html = (config.REPOSITORY_ROOT / "apps" / "web" / "titan-omega" / "index.html").read_text(
        encoding="utf-8"
    )
    # Both Markdown entry points must reject credential-bearing URLs and keep
    # image loads on HTTPS or the workspace's own origin.
    assert html.count("if (parsed.username || parsed.password) return null;") == 2
    assert html.count('if (![\\"http:\\", \\"https:\\"].includes(parsed.protocol)) return null;') == 2
    assert html.count('parsed.origin !== window.location.origin') == 2
    assert html.count('![\\"http:\\", \\"https:\\", \\"mailto:\\"].includes(parsed.protocol)') == 2
    assert 'referrerpolicy="no-referrer"' in html
    assert 'rel="noopener noreferrer"' in html
