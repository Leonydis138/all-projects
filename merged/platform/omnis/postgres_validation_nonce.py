"""PostgreSQL adapter for durable signed-validation nonce registration and consumption."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from uuid import UUID


_NONCE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_AUDIENCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MAX_LIFETIME = timedelta(seconds=900)


class ValidationNonceRegistryError(ValueError):
    """A nonce registration request is malformed or outside policy."""


class PostgresValidationNonceRegistry:
    """Tenant-scoped nonce registry using migration 021's atomic consume function.

    The supplied connection role must be the dedicated non-owner scheduler
    role: it registers and consumes a nonce before dispatch publication. The
    result collector verifies signed envelopes independently and does not use
    this adapter. Never pass an API-owner or sandbox connection.
    """

    def __init__(self, dsn: str, connect_factory: Callable[[], Any] | None = None):
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValidationNonceRegistryError("PostgreSQL validation nonce storage is not configured")
        self.dsn = dsn
        self.connect_factory = connect_factory

    def _connect(self):
        if self.connect_factory is not None:
            return self.connect_factory()
        try:
            from psycopg.rows import dict_row
            from .postgres_connection import connect_postgres
            return connect_postgres(self.dsn, dict_row, statement_timeout_ms=5000)
        except Exception as exc:
            raise RuntimeError("validation nonce registry is unavailable") from exc

    @staticmethod
    def _uuid(value: str, field: str) -> str:
        if not isinstance(value, str):
            raise ValidationNonceRegistryError(f"{field} must be a canonical UUID")
        try:
            parsed = str(UUID(value))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValidationNonceRegistryError(f"{field} must be a canonical UUID") from exc
        if parsed != value:
            raise ValidationNonceRegistryError(f"{field} must be a canonical UUID")
        return parsed

    @staticmethod
    def _nonce_digest(nonce: str) -> str:
        if not isinstance(nonce, str) or not _NONCE.fullmatch(nonce):
            raise ValidationNonceRegistryError("nonce must be a high-entropy URL-safe value")
        try:
            raw = nonce.encode("ascii")
        except UnicodeEncodeError as exc:
            raise ValidationNonceRegistryError("nonce must be ASCII URL-safe text") from exc
        return hashlib.sha256(raw).hexdigest()

    @staticmethod
    def _audience(value: str) -> str:
        if not isinstance(value, str) or not _AUDIENCE.fullmatch(value):
            raise ValidationNonceRegistryError("audience is invalid")
        return value

    @staticmethod
    def _expiry(value: datetime) -> datetime:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValidationNonceRegistryError("expires_at must be timezone-aware")
        return value.astimezone(timezone.utc)

    @staticmethod
    def _scope(cur, tenant_id: str, principal_id: str) -> None:
        cur.execute("SELECT set_config('omnis.tenant_id', %s, true)", (tenant_id,))
        cur.execute("SELECT set_config('omnis.principal_id', %s, true)", (principal_id,))

    def register(
        self,
        *,
        tenant_id: str,
        principal_id: str,
        attempt_id: str,
        audience: str,
        nonce: str,
        expires_at: datetime,
    ) -> None:
        """Persist a nonce digest before the scheduler dispatches its signed manifest."""
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        attempt = self._uuid(attempt_id, "attempt_id")
        target = self._audience(audience)
        digest = self._nonce_digest(nonce)
        expiry = self._expiry(expires_at)
        now = datetime.now(timezone.utc)
        if expiry <= now or expiry - now > _MAX_LIFETIME:
            raise ValidationNonceRegistryError("nonce expiry must be within the next 15 minutes")

        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, principal)
                cur.execute(
                    """INSERT INTO omnis.tenant_validation_nonce
                       (nonce_sha256, tenant_id, attempt_id, audience, expires_at)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (digest, tenant, attempt, target, expiry),
                )

    def consume(
        self,
        *,
        tenant_id: str,
        principal_id: str,
        attempt_id: str,
        audience: str,
        nonce: str,
        expires_at: datetime,
    ) -> bool:
        """Lock, cross-check the signed expiry, then atomically consume the nonce."""
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        attempt = self._uuid(attempt_id, "attempt_id")
        target = self._audience(audience)
        digest = self._nonce_digest(nonce)
        signed_expiry = self._expiry(expires_at)

        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, principal)
                cur.execute(
                    """SELECT expires_at, consumed_at
                       FROM omnis.tenant_validation_nonce
                       WHERE tenant_id = %s AND attempt_id = %s
                         AND audience = %s AND nonce_sha256 = %s
                       FOR UPDATE""",
                    (tenant, attempt, target, digest),
                )
                row = cur.fetchone()
                if row is None or row["consumed_at"] is not None:
                    return False
                stored_expiry = row["expires_at"]
                if stored_expiry.tzinfo is None:
                    stored_expiry = stored_expiry.replace(tzinfo=timezone.utc)
                else:
                    stored_expiry = stored_expiry.astimezone(timezone.utc)
                if stored_expiry != signed_expiry or stored_expiry <= datetime.now(timezone.utc):
                    return False
                cur.execute(
                    """SELECT omnis.consume_tenant_validation_nonce(%s, %s, %s, %s) AS consumed""",
                    (tenant, attempt, target, digest),
                )
                result = cur.fetchone()
                return result["consumed"] is True

    def consumer(
        self,
        *,
        tenant_id: str,
        principal_id: str,
        attempt_id: str,
        audience: str,
    ) -> Callable[[str, datetime], bool]:
        """Create the callback shape expected by validation_protocol.verify_manifest."""
        def consume_nonce(nonce: str, expires_at: datetime) -> bool:
            return self.consume(
                tenant_id=tenant_id,
                principal_id=principal_id,
                attempt_id=attempt_id,
                audience=audience,
                nonce=nonce,
                expires_at=expires_at,
            )
        return consume_nonce
