"""Authentication routes.

Password authentication remains unavailable until a reviewed database-backed
identity provider and tenant authorization layer are configured.
"""
from datetime import datetime, timedelta

import jwt
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel

from covenant.utils.config import settings

router = APIRouter()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/v1/auth/token")


class Token(BaseModel):
    access_token: str
    token_type: str


def create_access_token(data: dict):
    """Create a JWT only when a non-placeholder signing secret is configured."""
    secret = settings.JWT_SECRET
    if not secret or len(secret) < 32:
        raise RuntimeError("JWT signing is disabled until JWT_SECRET is configured.")
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, secret, algorithm=settings.JWT_ALGORITHM)


@router.post("/token", response_model=Token)
async def login(_form_data: OAuth2PasswordRequestForm = Depends()):
    """Fail closed; never issue a token for a hardcoded administrator account."""
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Password login is disabled until database-backed authentication and tenant authorization are configured.",
    )
