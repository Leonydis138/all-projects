# Author: Juan-Louw Greyling <juanlouw.greyling@gmail.com>
"""OMNIS gateway: one FastAPI app exposing the features of every merged project."""
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Annotated, Any, Optional
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator

from . import __version__, assistant, catalog, config, governance, inventory, mathops, sources, stats
from .audit import audit as memory_audit
from .postgres_audit import AuditIntegrityError, PostgresAuditLog
from .decision import Rule, default_engine
from .evidence import EvidenceLedger, EvidenceValidationError
from .postgres_evidence import EvidenceIntegrityError, PostgresEvidenceLedger
from .postgres_tenant_evidence import PostgresTenantEvidenceLedger
from .postgres_tenant_audit import (
    PostgresTenantAuditLog, TenantAuditIntegrityError, TenantAuditValidationError,
)
from .tenant_admin import TenantAdminError, TenantAdminStore, TenantAdminUnavailable
from .tenant_decision_rules import TenantDecisionRuleStore, TenantRuleError, TenantRuleUnavailable
from .tenant_assistant import TenantAssistantStore, TenantConversationError, TenantConversationUnavailable
from .tenant_usage import TenantUsageError, TenantUsageStore, TenantUsageUnavailable
from .engineering_jobs import EngineeringJobError, EngineeringJobStore, EngineeringJobUnavailable
from .code_intelligence import CodeAnalysisError, analyze_source
from .tenant_code_analysis import (TenantCodeAnalysisError, TenantCodeAnalysisStore,
                                   TenantCodeAnalysisUnavailable)
from .protocols import AEON, Context
from .recommend import Recommender
from .identity import IdentityUnavailable, InvalidCredential, Principal, authenticate_api_key
from .source_fetch import (
    SourceConfigurationError,
    SourcePolicyError,
    SourceUnavailable,
    acquire_and_attest,
    public_key_document,
)
from .validation_worker_runtime import build_worker_claim_router_from_env, build_worker_result_router_from_env


sources.wire()
app = FastAPI(title="OMNIS", version=__version__, description="All projects, one platform.")


def _configured_cors_origins(value: str | None) -> list[str]:
    """Parse and canonicalize exact browser origins; reject wildcards and URL paths."""
    origins = []
    for item in (value or "").split(","):
        candidate = item.strip()
        if not candidate:
            continue
        if candidate == "*":
            raise ValueError("OMNIS_CORS_ORIGINS must contain exact HTTP(S) origins, not wildcards")
        try:
            parsed = urlsplit(candidate)
            scheme = parsed.scheme.lower()
            hostname = parsed.hostname
            port = parsed.port  # Access validates malformed and out-of-range ports.
        except ValueError as exc:
            raise ValueError("OMNIS_CORS_ORIGINS contains a malformed origin") from exc
        if (
            scheme not in {"http", "https"}
            or not hostname
            or parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or any(character.isspace() for character in parsed.netloc)
            or parsed.netloc.endswith(":")
        ):
            raise ValueError("OMNIS_CORS_ORIGINS entries must be bare HTTP(S) origins without credentials or paths")
        host = hostname.lower()
        if ":" in host:  # Preserve brackets around IPv6 literals.
            host = f"[{host}]"
        default_port = 443 if scheme == "https" else 80
        authority = host if port is None or port == default_port else f"{host}:{port}"
        origins.append(f"{scheme}://{authority}")
    return list(dict.fromkeys(origins))


# Browser access is opt-in and origin-scoped. Bearer credentials are sent in
# Authorization headers; cookie credentials are deliberately not supported.
_cors_origins = _configured_cors_origins(os.environ.get("OMNIS_CORS_ORIGINS"))
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-OMNIS-Tenant"],
    max_age=600,
)
