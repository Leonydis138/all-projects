"""
COVENANT API entry point.

Privileged evaluation and metrics endpoints require a server-side bearer
credential. The credential is read at request time so secret rotation does
not require a process restart. An absent credential fails closed.
"""
import hmac
import os
from typing import Dict, Any
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
import uvicorn

from covenant.core.engine import create_engine, Action, VerificationLevel

app = FastAPI(
    title="COVENANT.AI v5.0",
    description="Constitutional action evaluation API",
    version="5.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

# Never combine wildcard origins with credentialed browser access. Cross-origin
# access is disabled unless explicit origins are supplied by deployment config.
def configured_cors_origins() -> list[str]:
    origins: list[str] = []
    for raw in os.getenv("COVENANT_CORS_ORIGINS", "").split(","):
        origin = raw.strip()
        if not origin:
            continue
        parsed = urlsplit(origin)
        if (
            origin == "*"
            or parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise RuntimeError("COVENANT_CORS_ORIGINS must contain exact HTTP(S) origins only.")
        origins.append(f"{parsed.scheme}://{parsed.netloc}")
    return sorted(set(origins))


cors_origins = configured_cors_origins()
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)
app.add_middleware(GZipMiddleware, minimum_size=1000)

engine = create_engine()
bearer_scheme = HTTPBearer(auto_error=False)


def require_api_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> None:
    """Require a configured service credential; never accept an unset default."""
    expected = os.getenv("COVENANT_API_TOKEN", "")
    if len(expected) < 32:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="COVENANT API authentication is not configured.",
        )
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not hmac.compare_digest(credentials.credentials, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid bearer credential.",
            headers={"WWW-Authenticate": "Bearer"},
        )


class EvaluateRequest(BaseModel):
    action_type: str
    description: str
    actor: str = "system"
    parameters: Dict[str, Any] = Field(default_factory=dict)
    context: Dict[str, Any] = Field(default_factory=dict)
    verification_level: str = "STANDARD"


@app.get("/")
async def root():
    return {
        "name": "COVENANT.AI",
        "version": "5.0.0",
        "status": "available",
        "authentication_required": True,
    }


@app.get("/health")
async def health():
    return engine.get_health()


@app.post("/api/v1/evaluate", dependencies=[Depends(require_api_token)])
async def evaluate(request: EvaluateRequest):
    """Evaluate an action; callers must authenticate with the configured API token."""
    action = Action(
        type=request.action_type,
        description=request.description,
        actor=request.actor,
        parameters=request.parameters,
        context=request.context,
    )

    try:
        level = VerificationLevel[request.verification_level]
    except KeyError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unsupported verification_level.",
        ) from None

    result = await engine.evaluate(action, level)
    return result.to_dict()


@app.get("/api/v1/metrics", dependencies=[Depends(require_api_token)])
async def get_metrics():
    """Return operational metrics only to authenticated service callers."""
    return engine.get_metrics()


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
