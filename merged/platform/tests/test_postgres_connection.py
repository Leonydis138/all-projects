"""Unit tests for PostgreSQL connection security policy."""
import pytest

from omnis.postgres_connection import (
    _root_certificate_for_remote,
    _sslmode_for_params,
)


@pytest.fixture(autouse=True)
def _clear_libpq_environment(monkeypatch):
    for name in ("PGSERVICE", "PGHOST", "PGHOSTADDR", "OMNIS_DB_SSLROOTCERT"):
        monkeypatch.delenv(name, raising=False)


def test_loopback_connections_may_use_plaintext(monkeypatch):
    for name in ("PGSERVICE", "PGHOST", "PGHOSTADDR"):
        monkeypatch.delenv(name, raising=False)
    assert _sslmode_for_params({"host": "localhost"}) == "disable"
    assert _sslmode_for_params({"host": "127.0.0.1", "hostaddr": "127.0.0.1"}) == "disable"
    assert _sslmode_for_params({"hostaddr": "127.0.0.1"}) == "disable"
    assert _sslmode_for_params({"host": "[::1]"}) == "disable"
    assert _sslmode_for_params({}) == "disable"


def test_remote_connections_require_verified_tls():
    assert _sslmode_for_params({"host": "db.example.net"}) == "verify-full"
    assert _sslmode_for_params({"host": "db.example.net", "hostaddr": "203.0.113.10"}) == "verify-full"


def test_remote_hostaddr_cannot_hide_behind_loopback_hostname():
    with pytest.raises(ValueError, match="loopback"):
        _sslmode_for_params({"host": "localhost", "hostaddr": "203.0.113.10"})


def test_environment_hostaddr_cannot_hide_behind_loopback_hostname(monkeypatch):
    monkeypatch.setenv("PGHOSTADDR", "203.0.113.10")
    with pytest.raises(ValueError, match="loopback"):
        _sslmode_for_params({"host": "localhost"})


def test_remote_hostaddr_requires_a_verifiable_hostname():
    with pytest.raises(ValueError, match="hostname"):
        _sslmode_for_params({"hostaddr": "203.0.113.10"})


def test_hostless_libpq_environment_overrides_are_rejected(monkeypatch):
    monkeypatch.setenv("PGHOST", "db.remote.example")
    with pytest.raises(ValueError, match="hostless"):
        _sslmode_for_params({})


def test_service_based_dsns_are_rejected_without_resolved_host():
    with pytest.raises(ValueError, match="service"):
        _sslmode_for_params({"service": "remote-db"})


def test_service_environment_is_rejected_even_with_local_host(monkeypatch):
    monkeypatch.setenv("PGSERVICE", "remote-db")
    with pytest.raises(ValueError, match="service"):
        _sslmode_for_params({"host": "localhost"})


def test_remote_tls_uses_packaged_trust_store():
    import certifi
    from pathlib import Path

    assert _root_certificate_for_remote() == certifi.where()
    assert Path(_root_certificate_for_remote()).is_file()


def test_remote_tls_accepts_explicit_trust_bundle(tmp_path, monkeypatch):
    bundle = tmp_path / "custom-root.crt"
    bundle.write_text("test certificate bundle")
    monkeypatch.setenv("OMNIS_DB_SSLROOTCERT", str(bundle))
    assert _root_certificate_for_remote() == str(bundle)


def test_remote_tls_rejects_missing_explicit_trust_bundle(monkeypatch):
    monkeypatch.setenv("OMNIS_DB_SSLROOTCERT", "/not/a/real/ca-bundle.crt")
    with pytest.raises(ValueError, match="does not exist"):
        _root_certificate_for_remote()


def test_connection_sets_statement_timeout_after_startup(monkeypatch):
    import sys
    import types

    calls = {}

    class FakeConnection:
        def __init__(self):
            self.autocommit = False
            self.closed = False
            self.executed = []

        def execute(self, query, params):
            self.executed.append((query, params))

        def close(self):
            self.closed = True

    connection = FakeConnection()
    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.connect = lambda dsn, **kwargs: calls.update(
        {"dsn": dsn, "kwargs": kwargs}
    ) or connection
    fake_conninfo = types.ModuleType("psycopg.conninfo")
    fake_conninfo.conninfo_to_dict = lambda dsn: {"host": "db.example.net"}
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.conninfo", fake_conninfo)

    from omnis.postgres_connection import connect_postgres

    result = connect_postgres(
        "postgresql://user:pass@db.example.net/db",
        object(),
        statement_timeout_ms=12345,
    )

    assert result is connection
    assert "options" not in calls["kwargs"]
    assert calls["kwargs"]["sslmode"] == "verify-full"
    assert connection.executed == [
        ("SELECT set_config('statement_timeout', %s, false)", ("12345ms",))
    ]
    assert connection.autocommit is False
    assert connection.closed is False


def test_connection_closes_if_session_timeout_cannot_be_set(monkeypatch):
    import sys
    import types

    class FakeConnection:
        autocommit = False
        closed = False

        def execute(self, query, params):
            raise RuntimeError("session setup failed")

        def close(self):
            self.closed = True

    connection = FakeConnection()
    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.connect = lambda dsn, **kwargs: connection
    fake_conninfo = types.ModuleType("psycopg.conninfo")
    fake_conninfo.conninfo_to_dict = lambda dsn: {"host": "localhost"}
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.conninfo", fake_conninfo)

    from omnis.postgres_connection import connect_postgres

    with pytest.raises(RuntimeError, match="session setup failed"):
        connect_postgres("postgresql://localhost/db", object())

    assert connection.closed is True



def test_connection_identity_logs_only_sanitized_server_fields_once(monkeypatch, caplog):
    from types import SimpleNamespace
    import logging
    import omnis.postgres_connection as policy

    monkeypatch.setattr(policy, "_IDENTITY_LOGGED", False)
    connection = SimpleNamespace(info=SimpleNamespace(
        host="ep-example.neon.tech",
        port=5432,
        dbname="neondb",
        user="omnis_app",
        server_version=160004,
    ))

    with caplog.at_level(logging.INFO, logger="omnis.postgres_connection"):
        policy._log_connection_identity(connection)
        policy._log_connection_identity(connection)

    assert caplog.text.count("OMNIS PostgreSQL server identity") == 1
    assert "ep-example.neon.tech" in caplog.text
    assert "neondb" in caplog.text
    assert "omnis_app" in caplog.text
    assert "password" not in caplog.text.lower()
