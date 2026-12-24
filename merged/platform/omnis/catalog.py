# Author: Juan-Louw Greyling <juanlouw.greyling@gmail.com>
"""Project catalog: every merged repo, what it is, and where its features surface in the platform."""
import json
from functools import lru_cache

from .config import CATALOG, PROJECTS_CATALOG

# project path -> how the platform exposes its features
FEATURES = {
    "services/covenant": ["POST /v1/govern", "COVENANT gate on selected decision/recommendation/protocol/assistant actions",
                          "tamper-evident request and decision audit (/v1/audit)"],
    "services/autonomous-ai": ["POST /v1/decide", "POST /v1/recommend"],
    "services/aeon-engine": ["POST /v1/protocols/respond", "POST /v1/protocols/feedback"],
    "tools/self-improving-code-analyzer": ["POST /v1/math/gcd-lcm"],
    "research/circuit-lower-bounds": ["POST /v1/stats/ab", "POST /v1/stats/posterior"],
    "apps/sites/portfolio": ["served at /sites/portfolio"],
    "apps/sites/jacobsbay-site": ["served at /sites/jacobsbay"],
    "apps/web/hybrid-sat-solver-portal": ["served at /sites/sat-portal"],
    "apps/web/omnigpt-web": ["POST /v1/assistant (governed Claude chat)"],
    "apps/web/neural-sovereign": ["POST /v1/assistant (governed Claude chat)"],
    "apps/web/titan-omega": ["served at /sites/titan-omega", "local-first browser workspace; no account sync or remote code execution"],
    "apps/web/omnis-command": ["served at /sites/omnis-command", "responsive operator UI for live catalog, tenant engineering proposals, governance, and evidence inspection"],
    "integrations/ai-lounge-toolkit": ["registered connector package and five Claude-compatible skills", "tenant-authenticated metadata: GET /v1/tenant/connectors/ai-lounge", "remote AI Lounge MCP endpoint: https://mcp.lounge.ai/mcp", "OAuth 2.1/PKCE login is completed by a compatible MCP client; OMNIS proxy is not enabled"],
}


@lru_cache
def load() -> dict:
    if CATALOG.exists():
        data = json.loads(CATALOG.read_text())
    else:
        data = {"projects": [], "totals": {}}

    # The generated inventory describes the immutable source archive. Merge in
    # maintained root projects that were added after that snapshot, without
    # inventing file/language metrics for projects not scanned by inventory.py.
    root_paths: set[str] = set()
    if PROJECTS_CATALOG.exists():
        registry = json.loads(PROJECTS_CATALOG.read_text())
        for project in registry.get("projects", []):
            path = project.get("path")
            if not isinstance(path, str) or not path:
                continue
            root_paths.add(path)
            if not any(existing.get("path") == path for existing in data["projects"]):
                data["projects"].append(dict(project))

    for p in data["projects"]:
        path = p["path"]
        fallback = [f"maintained at {path}"] if path in root_paths else [
            "standalone (run from merged/sources/" + path + ")"
        ]
        p["platform_features"] = FEATURES.get(path, fallback)
    return data
