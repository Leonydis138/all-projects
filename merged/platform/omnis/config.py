# Author: Juan-Louw Greyling <juanlouw.greyling@gmail.com>
"""Paths and settings. Everything is overridable through environment variables."""
import os
from pathlib import Path

PLATFORM_DIR = Path(__file__).resolve().parent.parent
REPOSITORY_ROOT = PLATFORM_DIR.parents[1]
SOURCES = Path(os.environ.get("OMNIS_SOURCES", PLATFORM_DIR.parent / "sources")).resolve()
CATALOG = Path(os.environ.get("OMNIS_CATALOG", PLATFORM_DIR / "catalog.json"))
PROJECTS_CATALOG = Path(os.environ.get("OMNIS_PROJECTS_CATALOG", REPOSITORY_ROOT / "projects.json"))

# Hosted inference. OpenRouter remains the default; BlockRun is an explicit,
# anonymous no-key option restricted by operator declaration to public data.
INFERENCE_PROVIDER = os.environ.get("OMNIS_INFERENCE_PROVIDER", "openrouter").strip().lower()
if INFERENCE_PROVIDER not in {"openrouter", "blockrun"}:
    raise ValueError("OMNIS_INFERENCE_PROVIDER must be 'openrouter' or 'blockrun'")

OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
OPENROUTER_BASE_URL = os.environ.get(
    "OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"
).rstrip("/")
OPENROUTER_MODEL = os.environ.get("OPENROUTER_MODEL", "openrouter/free").strip()
try:
    OPENROUTER_TIMEOUT_SECONDS = float(os.environ.get("OPENROUTER_TIMEOUT_SECONDS", "120"))
except ValueError as exc:
    raise ValueError("OPENROUTER_TIMEOUT_SECONDS must be numeric") from exc
if not 1 <= OPENROUTER_TIMEOUT_SECONDS <= 600:
    raise ValueError("OPENROUTER_TIMEOUT_SECONDS must be between 1 and 600")
if not OPENROUTER_MODEL:
    raise ValueError("OPENROUTER_MODEL must not be blank")

BLOCKRUN_BASE_URL = os.environ.get(
    "OMNIS_BLOCKRUN_BASE_URL", "https://blockrun.ai/api/v1"
).rstrip("/")
BLOCKRUN_MODEL = os.environ.get(
    "OMNIS_BLOCKRUN_MODEL", "nvidia/nemotron-3.5-lightning"
).strip()
try:
    BLOCKRUN_TIMEOUT_SECONDS = float(os.environ.get("OMNIS_BLOCKRUN_TIMEOUT_SECONDS", "60"))
except ValueError as exc:
    raise ValueError("OMNIS_BLOCKRUN_TIMEOUT_SECONDS must be numeric") from exc
if not 1 <= BLOCKRUN_TIMEOUT_SECONDS <= 180:
    raise ValueError("OMNIS_BLOCKRUN_TIMEOUT_SECONDS must be between 1 and 180")
if not BLOCKRUN_MODEL:
    raise ValueError("OMNIS_BLOCKRUN_MODEL must not be blank")
BLOCKRUN_PUBLIC_DATA_ONLY = (
    os.environ.get("OMNIS_BLOCKRUN_PUBLIC_DATA_ONLY", "").strip().lower()
    in {"1", "true", "yes", "on"}
)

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
