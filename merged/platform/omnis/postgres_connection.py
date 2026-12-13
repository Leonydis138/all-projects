"""Shared PostgreSQL connection policy for OMNIS ledger adapters."""
from __future__ import annotations

import ipaddress
import logging
import os
import threading
from pathlib import Path
from typing import Any


_LOG = logging.getLogger(__name__)
_IDENTITY_LOG_LOCK = threading.Lock()
_IDENTITY_LOGGED = False


def _log_connection_identity(connection: Any) -> None:
    """Log non-secret server identity once; never log DSNs or credentials."""
    global _IDENTITY_LOGGED
    if _IDENTITY_LOGGED:
        return
    info = getattr(connection, "info", None)
    if info is None:
        return
    with _IDENTITY_LOG_LOCK:
        if _IDENTITY_LOGGED:
            return
        _LOG.info(
            "OMNIS PostgreSQL server identity host=%s port=%s database=%s user=%s server_version=%s",
            getattr(info, "host", None), getattr(info, "port", None),
            getattr(info, "dbname", None), getattr(info, "user", None),
            getattr(info, "server_version", None),
        )
        _IDENTITY_LOGGED = True


def _sslmode_for_params(params: dict[str, str]) -> str:
    if params.get("service") or os.environ.get("PGSERVICE"):
        raise ValueError("libpq service-based PostgreSQL DSNs are unsupported; specify explicit connection parameters")
    raw_host = params.get("host") or ""
    raw_hostaddr = params.get("hostaddr")
    if not raw_host and os.environ.get("PGHOST"):
        raise ValueError("hostless PostgreSQL DSNs using PGHOST are unsupported; specify host in OMNIS_DATABASE_URL")
    if not raw_hostaddr and os.environ.get("PGHOSTADDR"):
        raw_hostaddr = os.environ["PGHOSTADDR"]
    hosts = [item.strip().lower() for item in raw_host.split(",") if item.strip()]
    hostaddrs = [item.strip() for item in (raw_hostaddr or "").split(",") if item.strip()]
    local_names = {"localhost"}

    def is_loopback(address: str) -> bool:
        if address.startswith("[") and address.endswith("]"):
            address = address[1:-1]
        try:
            return ipaddress.ip_address(address).is_loopback
        except ValueError:
            return False

    if not hosts and not hostaddrs:
        return "disable"  # unambiguous libpq default local Unix socket

    addresses_are_local = all(is_loopback(address) for address in hostaddrs)
    if not hosts:
        if hostaddrs and addresses_are_local:
            return "disable"
        raise ValueError("remote PostgreSQL DSNs must include a hostname for TLS verification")

    host_is_local = all(
        host in local_names or host.startswith("/") or is_loopback(host)
        for host in hosts
    )
    if host_is_local and addresses_are_local:
        return "disable"
    if hostaddrs and host_is_local:
        raise ValueError("a remote hostaddr cannot be paired with a loopback PostgreSQL hostname")
    return "verify-full"


def _root_certificate_for_remote() -> str:
    """Return a trusted CA bundle path without weakening hostname verification."""
    configured = os.environ.get("OMNIS_DB_SSLROOTCERT", "").strip()
    if configured:
        candidate = Path(configured).expanduser()
    else:
        try:
            import certifi
        except ImportError as exc:
            raise RuntimeError(
                "remote PostgreSQL TLS requires certifi or OMNIS_DB_SSLROOTCERT"
            ) from exc
        candidate = Path(certifi.where())
    if not candidate.is_file():
        raise ValueError("PostgreSQL TLS root certificate bundle does not exist")
    return str(candidate)


def connect_postgres(dsn: str, row_factory: Any, *, statement_timeout_ms: int = 10_000):
    """Connect with verified TLS for remote hosts and bounded database operations."""
    try:
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
    except ImportError as exc:
        raise RuntimeError("PostgreSQL storage requires psycopg; install platform requirements") from exc

    sslmode = _sslmode_for_params(conninfo_to_dict(dsn))
    timeout = int(statement_timeout_ms)
    if timeout < 0:
        raise ValueError("statement timeout must be non-negative")
    connection_options = {
        "row_factory": row_factory,
        "sslmode": sslmode,
        "connect_timeout": 5,
    }
    if sslmode == "verify-full":
        connection_options["sslrootcert"] = _root_certificate_for_remote()

    # Neon transaction poolers reject statement_timeout when sent in the
    # PostgreSQL startup packet. Set it as a session parameter after connect,
    # while autocommit is enabled so callers can still issue SET TRANSACTION
    # before their first transactional statement.
    connection = psycopg.connect(dsn, **connection_options)
    _log_connection_identity(connection)
    try:
        connection.autocommit = True
        connection.execute(
            "SELECT set_config('statement_timeout', %s, false)",
            (f"{timeout}ms",),
        )
        connection.autocommit = False
    except Exception:
        connection.close()
        raise
    return connection
