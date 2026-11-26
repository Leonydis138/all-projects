"""Unit tests for the isolated validation nonce database adapter."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib

import pytest

from omnis.tenant_validation_nonce import (
    TenantValidationNonceError,
    TenantValidationNonceStore,
)


TENANT = "a3d7a1b4-1b2c-4d5e-8f90-123456789abc"
ACTOR = "1a2b3c4d-5e6f-4789-8abc-123456789abc"
ATTEMPT = "2a2b3c4d-5e6f-4789-8abc-123456789abc"
RAW_NONCE = "A" * 43


class FakeCursor:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, query, params=()):
        self.calls.append((query, params))

    def fetchone(self):
        return self.result


class FakeConnection:
    def __init__(self, result):
        self.cursor_instance = FakeCursor(result)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def cursor(self):
        return self.cursor_instance


def test_issue_persists_only_digest_and_returns_raw_nonce_once(monkeypatch):
    expires = datetime(2026, 11, 26, 12, 5, tzinfo=timezone.utc)
    db = FakeConnection({"expires_at": expires})
    monkeypatch.setattr("omnis.tenant_validation_nonce.secrets.token_urlsafe", lambda _: RAW_NONCE)
    store = TenantValidationNonceStore("postgresql://unused", connect_factory=lambda: db)

    result = store.issue(TENANT, ACTOR, ATTEMPT, ttl_seconds=120)

    insert = next(call for call in db.cursor_instance.calls if "INSERT INTO" in call[0])
    assert result["nonce"] == RAW_NONCE
    assert result["expires_at"] == expires.isoformat()
    assert hashlib.sha256(RAW_NONCE.encode("ascii")).hexdigest() in insert[1]
    assert RAW_NONCE not in insert[1]
    assert insert[1][-1] == 120
    assert any("omnis.tenant_id" in call[0] for call in db.cursor_instance.calls)
    assert any("omnis.principal_id" in call[0] for call in db.cursor_instance.calls)


@pytest.mark.parametrize("ttl", [True, False, 0, 29, 901, 1.5, "300"])
def test_issue_rejects_invalid_ttl_without_database_access(ttl):
    store = TenantValidationNonceStore("postgresql://unused", connect_factory=lambda: pytest.fail("DB must not be touched"))
    with pytest.raises(TenantValidationNonceError):
        store.issue(TENANT, ACTOR, ATTEMPT, ttl_seconds=ttl)


@pytest.mark.parametrize("raw", ["", "short", "A" * 42, "A" * 44, "!" * 43])
def test_consume_rejects_malformed_nonce_without_database_access(raw):
    store = TenantValidationNonceStore("postgresql://unused", connect_factory=lambda: pytest.fail("DB must not be touched"))
    with pytest.raises(TenantValidationNonceError):
        store.consume(TENANT, ACTOR, ATTEMPT, "omnis-validation-collector", raw)


def test_consume_hashes_nonce_and_returns_database_decision():
    db = FakeConnection({"consumed": True})
    store = TenantValidationNonceStore("postgresql://unused", connect_factory=lambda: db)

    assert store.consume(TENANT, ACTOR, ATTEMPT, "omnis-validation-collector", RAW_NONCE) is True

    call = next(call for call in db.cursor_instance.calls if "consume_tenant_validation_nonce" in call[0])
    assert call[1] == (
        TENANT,
        ATTEMPT,
        "omnis-validation-collector",
        hashlib.sha256(RAW_NONCE.encode("ascii")).hexdigest(),
    )
    assert RAW_NONCE not in call[1]


def test_consume_returns_false_for_replay_or_expiry():
    db = FakeConnection({"consumed": False})
    store = TenantValidationNonceStore("postgresql://unused", connect_factory=lambda: db)
    assert store.consume(TENANT, ACTOR, ATTEMPT, "omnis-validation-collector", RAW_NONCE) is False


@pytest.mark.parametrize("value", ["", "bad audience", "../collector", "a" * 129])
def test_invalid_audience_is_rejected(value):
    store = TenantValidationNonceStore("postgresql://unused", connect_factory=lambda: pytest.fail("DB must not be touched"))
    with pytest.raises(TenantValidationNonceError):
        store.consume(TENANT, ACTOR, ATTEMPT, value, RAW_NONCE)


def test_invalid_uuid_is_rejected_before_database_access():
    store = TenantValidationNonceStore("postgresql://unused", connect_factory=lambda: pytest.fail("DB must not be touched"))
    with pytest.raises(TenantValidationNonceError):
        store.consume("not-a-uuid", ACTOR, ATTEMPT, "omnis-validation-collector", RAW_NONCE)
