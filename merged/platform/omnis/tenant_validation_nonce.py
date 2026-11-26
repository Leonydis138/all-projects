"""Tenant-scoped, one-time nonce provisioning for isolated validation workers.

This adapter provisions raw nonces once and persists only their SHA-256 digests.
Collectors must verify the signed manifest before calling consume(); this module
does not verify signatures, execute patches, or expose an API route.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from typing import Any, Callable
from uuid import UUID


_AUDIENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_RAW_NONCE = re.compile(r"[A-Za-z0-9_-]{43}")


class TenantValidationNonceError(ValueError):
    """A validation nonce request is malformed or outside policy."""


class TenantValidationNonceUnavailable(RuntimeError):
    """The dedicated validation nonce database boundary is unavailable."""


class TenantValidationNonceStore:
    """Database adapter intended only for separately provisioned worker roles."""

    def __init__(self, dsn: str, connect_factory: Callable[[], Any] | None = None):
        if not isinstance(dsn, str) or not dsn.strip():
            raise TenantValidationNonceUnavailable("validation nonce storage is not configured")
        self.dsn = dsn
        self.connect_factory = connect_factory

    def _connect(self):
        if self.connect_factory:
            return self.connect_factory()
        try:
            from psycopg.rows import dict_row
            from .postgres_connection import connect_postgres
            return connect_postgres(self.dsn, dict_row, statement_timeout_ms=5000)
        except Exception as exc:
            raise TenantValidationNonceUnavailable(
                "validation nonce storage is unavailable"
            ) from exc

    @staticmethod
    def _uuid(value: str, field: str) -> str:
        try:
            return str(UUID(str(value)))
        except (ValueError, TypeError, AttributeError) as exc:
            raise TenantValidationNonceError(f"{field} must be a UUID") from exc

    @staticmethod
    def _validate_audience(audience: str) -> str:
        if not isinstance(audience, str) or not _AUDIENCE.fullmatch(audience):
            raise TenantValidationNonceError("audience is invalid")
        return audience

    @staticmethod
    def _scope(cur, tenant: str, principal: str) -> None:
        cur.execute("SELECT set_config('omnis.tenant_id', %s, true)", (tenant,))
        cur.execute("SELECT set_config('omnis.principal_id', %s, true)", (principal,))

    def issue(
        self,
        tenant_id: str,
        principal_id: str,
        attempt_id: str,
        audience: str = "omnis-validation-collector",
        ttl_seconds: int = 300,
    ) -> dict[str, str]:
        """Persist a digest and return the raw capability exactly once."""
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        attempt = self._uuid(attempt_id, "attempt_id")
        audience = self._validate_audience(audience)
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 30 <= ttl_seconds <= 900:
            raise TenantValidationNonceError("ttl_seconds must be between 30 and 900")

        raw_nonce = secrets.token_urlsafe(32)
        digest = hashlib.sha256(raw_nonce.encode("ascii")).hexdigest()
        try:
            with self._connect() as db:
                with db.cursor() as cur:
                    self._scope(cur, tenant, principal)
                    cur.execute(
                        """INSERT INTO omnis.tenant_validation_nonce
                           (nonce_sha256, tenant_id, attempt_id, audience, expires_at)
                           VALUES (%s, %s, %s, %s,
                                   clock_timestamp() + (%s * interval '1 second'))
                           RETURNING expires_at""",
                        (digest, tenant, attempt, audience, ttl_seconds),
                    )
                    row = cur.fetchone()
            expires_at = row["expires_at"]
            return {
                "tenant_id": tenant,
                "attempt_id": attempt,
                "audience": audience,
                "nonce": raw_nonce,
                "expires_at": expires_at.isoformat(),
            }
        except TenantValidationNonceError:
            raise
        except Exception as exc:
            # Never include nonce material or database exception text in errors.
            raise TenantValidationNonceUnavailable(
                "validation nonce could not be provisioned"
            ) from exc

    def consume(
        self,
        tenant_id: str,
        principal_id: str,
        attempt_id: str,
        audience: str,
        raw_nonce: str,
    ) -> bool:
        """Atomically consume a nonce after the caller verifies its signed manifest."""
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        attempt = self._uuid(attempt_id, "attempt_id")
        audience = self._validate_audience(audience)
        if not isinstance(raw_nonce, str) or not _RAW_NONCE.fullmatch(raw_nonce):
            raise TenantValidationNonceError("nonce is malformed")

        digest = hashlib.sha256(raw_nonce.encode("ascii")).hexdigest()
        try:
            with self._connect() as db:
                with db.cursor() as cur:
                    self._scope(cur, tenant, principal)
                    cur.execute(
                        """SELECT omnis.consume_tenant_validation_nonce(
                               %s, %s, %s, %s
                           ) AS consumed""",
                        (tenant, attempt, audience, digest),
                    )
                    row = cur.fetchone()
            return bool(row["consumed"])
        except TenantValidationNonceError:
            raise
        except Exception as exc:
            raise TenantValidationNonceUnavailable(
                "validation nonce could not be consumed"
            ) from exc
