"""Fail-closed COVENANT deployment configuration."""
from typing import List
from urllib.parse import urlsplit

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_nested_delimiter="__",
        case_sensitive=False,
    )

    # A deployment is production unless explicitly marked otherwise.
    APP_ENV: str = "production"
    DEBUG: bool = False
    HOST: str = "0.0.0.0"
    PORT: int = 8000

    # No built-in database credentials or localhost fallback.
    DATABASE_URL: str | None = None
    DATABASE_POOL_SIZE: int = 20
    REDIS_URL: str | None = None

    # No placeholder signing secrets.
    SECRET_KEY: str | None = None
    JWT_SECRET: str | None = None
    JWT_ALGORITHM: str = "HS512"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60

    # Cross-origin access and host routing are explicit deployment choices.
    CORS_ORIGINS: List[str] = Field(default_factory=list)
    ALLOWED_HOSTS: List[str] = Field(default_factory=list)

    ENABLE_QUANTUM_OPTIMIZATION: bool = False
    ENABLE_BLOCKCHAIN: bool = False

    @model_validator(mode="after")
    def validate_deployment_security(self):
        environment = self.APP_ENV.strip().lower()
        if environment not in {"production", "prod", "staging"}:
            return self

        if self.DEBUG:
            raise ValueError("DEBUG must be false in production and staging.")

        if not self.DATABASE_URL:
            raise ValueError("DATABASE_URL must be explicitly configured.")
        database = urlsplit(self.DATABASE_URL)
        if (
            database.scheme not in {"postgresql", "postgresql+asyncpg"}
            or not database.hostname
            or database.hostname.lower() in {"localhost", "127.0.0.1", "::1"}
            or database.username in {"covenant", "postgres"}
            or database.password in {"covenant", "postgres", "password"}
        ):
            raise ValueError("DATABASE_URL must identify a non-local deployment database with non-default credentials.")

        for name, secret in (("SECRET_KEY", self.SECRET_KEY), ("JWT_SECRET", self.JWT_SECRET)):
            if not secret or len(secret) < 32 or secret.lower() in {
                "change_me_in_production",
                "change-me-in-production",
                "jwt-secret-change-me",
                "secret",
            }:
                raise ValueError(f"{name} must be a non-placeholder secret of at least 32 characters.")

        if not self.CORS_ORIGINS or "*" in self.CORS_ORIGINS:
            raise ValueError("CORS_ORIGINS must contain exact frontend origins; wildcard CORS is forbidden.")
        for origin in self.CORS_ORIGINS:
            parsed = urlsplit(origin)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("CORS_ORIGINS must contain exact HTTP(S) origins only.")

        if not self.ALLOWED_HOSTS or "*" in self.ALLOWED_HOSTS:
            raise ValueError("ALLOWED_HOSTS must be an explicit host allowlist.")
        return self


settings = Settings()
