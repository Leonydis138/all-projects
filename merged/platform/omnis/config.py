# Author: Juan-Louw Greyling <juanlouw.greyling@gmail.com>
"""Paths and settings. Everything is overridable through environment variables."""
import os
from pathlib import Path

PLATFORM_DIR = Path(__file__).resolve().parent.parent
REPOSITORY_ROOT = PLATFORM_DIR.parents[1]
SOURCES = Path(os.environ.get("OMNIS_SOURCES", PLATFORM_DIR.parent / "sources")).resolve()
CATALOG = Path(os.environ.get("OMNIS_CATALOG", PLATFORM_DIR / "catalog.json"))
PROJECTS_CATALOG = Path(os.environ.get("OMNIS_PROJECTS_CATALOG", REPOSITORY_ROOT / "projects.json"))

# Inference is deliberately local/self-hosted: no paid hosted-model credentials.
OLLAMA_BASE_URL = os.environ.get("OMNIS_OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("OMNIS_OLLAMA_MODEL", "qwen2.5:3b")
try:
    OLLAMA_TIMEOUT_SECONDS = float(os.environ.get("OMNIS_OLLAMA_TIMEOUT_SECONDS", "90"))
except ValueError as exc:
    raise ValueError("OMNIS_OLLAMA_TIMEOUT_SECONDS must be numeric") from exc
if not 1 <= OLLAMA_TIMEOUT_SECONDS <= 600:
    raise ValueError("OMNIS_OLLAMA_TIMEOUT_SECONDS must be between 1 and 600")

API_TOKEN = os.environ.get("OMNIS_API_TOKEN", "")
_raw_database_url = os.environ.get("OMNIS_DATABASE_URL")
if _raw_database_url is not None and not _raw_database_url.strip():
    raise ValueError("OMNIS_DATABASE_URL is set but blank; refusing to fall back to volatile storage")
DATABASE_URL = _raw_database_url.strip() if _raw_database_url is not None else ""

# Static sites served by the gateway: url name -> resolved project directory.
# Archived source sites stay under SOURCES; maintained root projects use REPOSITORY_ROOT.
STATIC_SITES = {
    "portfolio": SOURCES / "apps/sites/portfolio",
    "jacobsbay": SOURCES / "apps/sites/jacobsbay-site",
    "sat-portal": SOURCES / "apps/web/hybrid-sat-solver-portal",
    "titan-omega": REPOSITORY_ROOT / "apps/web/titan-omega",
    "omnis-command": REPOSITORY_ROOT / "apps/web/omnis-command",
}
