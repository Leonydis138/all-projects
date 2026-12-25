import asyncio
import ast
import os
from types import SimpleNamespace

import pytest
from pathlib import Path
from fastapi import HTTPException
from pydantic import ValidationError

os.environ.setdefault("APP_ENV", "development")

from covenant.api.auth_routes import create_access_token, login
from covenant.utils.config import Settings, settings


def secure_production_settings(**overrides):
    values = {
        "APP_ENV": "production",
        "DATABASE_URL": "postgresql+asyncpg://atlas_app:high-entropy-db-password@db.example.net/covenant",
        "SECRET_KEY": "s" * 48,
        "JWT_SECRET": "j" * 48,
        "CORS_ORIGINS": ["https://atlas.example.com"],
        "ALLOWED_HOSTS": ["atlas.example.com"],
    }
    values.update(overrides)
    return Settings(**values)


def test_production_configuration_requires_explicit_database_and_secrets():
    with pytest.raises(ValidationError):
        Settings(APP_ENV="production")


def test_production_configuration_accepts_explicit_secure_values():
    config = secure_production_settings()
    assert config.DEBUG is False
    assert config.DATABASE_URL.startswith("postgresql+asyncpg://")
    assert config.CORS_ORIGINS == ["https://atlas.example.com"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"DEBUG": True},
        {"DATABASE_URL": "postgresql+asyncpg://covenant:covenant@localhost/covenant"},
        {"JWT_SECRET": "jwt-secret-change-me"},
        {"SECRET_KEY": "change-me-in-production"},
        {"CORS_ORIGINS": ["*"]},
        {"ALLOWED_HOSTS": ["*"]},
    ],
)
def test_production_configuration_rejects_insecure_values(overrides):
    with pytest.raises(ValidationError):
        secure_production_settings(**overrides)


def test_static_admin_admin_login_is_disabled():
    with pytest.raises(HTTPException) as exc:
        asyncio.run(login(SimpleNamespace(username="admin", password="admin")))
    assert exc.value.status_code == 503


def test_jwt_signing_fails_when_secret_is_missing():
    assert settings.JWT_SECRET is None
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        create_access_token({"sub": "test"})

def test_unscoped_covenant_api_and_metrics_fail_closed():
    main_path = Path(__file__).resolve().parents[1] / "src/covenant/main.py"
    source = main_path.read_text(encoding="utf-8")
    ast.parse(source)
    assert "deny_unscoped_api_until_tenant_auth" in source
    assert 'path == "/api/v1"' in source
    assert 'path.startswith("/api/v1/")' in source
    assert 'path == "/metrics"' in source
    assert "allow_credentials=False" in source
    assert 'allow_methods=["*"]' not in source

def test_covenant_generator_does_not_reintroduce_insecure_defaults():
    generator = Path(__file__).resolve().parents[2] / "generate_all_files.py"
    source = generator.read_text(encoding="utf-8")
    ast.parse(source)
    assert 'if form_data.username == "admin" and form_data.password == "admin"' not in source
    assert 'DATABASE_URL: str = "postgresql+asyncpg://covenant:covenant@localhost' not in source
    assert 'POSTGRES_PASSWORD: covenant' not in source
    assert 'DEBUG: bool = True' not in source
    assert "model_validator" in source
