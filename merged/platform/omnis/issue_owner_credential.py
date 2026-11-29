"""Issue the first owner credential for an already-provisioned OMNIS tenant.

The token is displayed exactly once after the credential and audit event commit.
Use a dedicated provisioning DSN; never configure that DSN as the API runtime DSN.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from uuid import UUID


def _required_env(name: str, minimum: int = 1) -> str:
    value = os.environ.get(name, "")
    if len(value) < minimum:
        raise SystemExit(f"{name} must be configured (minimum {minimum} characters)")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Issue a one-time owner API credential for an existing OMNIS tenant."
    )
    parser.add_argument("--tenant-id", required=True, help="existing tenant UUID")
    parser.add_argument("--email", required=True, help="email of an active tenant owner")
    parser.add_argument("--label", default="initial-owner", help="credential label")
    parser.add_argument("--expires-in-days", type=int, default=90, choices=range(1, 366))
    args = parser.parse_args()

    try:
        tenant_id = str(UUID(args.tenant_id))
    except (ValueError, TypeError, AttributeError):
        raise SystemExit("--tenant-id must be a UUID")
    email = args.email.strip().lower()
    label = args.label.strip()
    if not 3 <= len(email) <= 320 or email.count("@") != 1:
        raise SystemExit("--email must be a valid-looking email address")
    if not 1 <= len(label) <= 100:
        raise SystemExit("--label must contain 1-100 characters")

    dsn = _required_env("OMNIS_PROVISIONING_DATABASE_URL")
    pepper = _required_env("OMNIS_API_KEY_PEPPER", 32)

    try:
        from psycopg.rows import dict_row
        from .postgres_connection import connect_postgres
        from .postgres_tenant_audit import PostgresTenantAuditLog
        from .tenant_admin import TenantAdminStore

        # Resolve the owner using the explicit tenant/email pair. The
        # provisioning DSN is privileged and is never used by the API runtime.
        with connect_postgres(dsn, dict_row, statement_timeout_ms=5_000) as db:
            with db.cursor() as cur:
                cur.execute("SELECT set_config('omnis.tenant_id', %s, true)", (tenant_id,))
                cur.execute(
                    """SELECT p.principal_id
                       FROM omnis.tenant_membership AS m
                       JOIN omnis.principal AS p ON p.principal_id = m.principal_id
                       JOIN omnis.tenant AS t ON t.tenant_id = m.tenant_id
                       WHERE m.tenant_id = %s
                         AND lower(p.email) = %s
                         AND m.role = 'owner'
                         AND m.status = 'active'
                         AND p.status = 'active'
                         AND t.status = 'active'
                       LIMIT 1""",
                    (tenant_id, email),
                )
                owner = cur.fetchone()
        if owner is None:
            raise SystemExit("no active owner with that email exists in the selected tenant")

        principal_id = str(owner["principal_id"])
        store = TenantAdminStore(dsn, pepper)
        audit = PostgresTenantAuditLog(dsn)
        issued = store.issue_credential(
            tenant_id=tenant_id,
            principal_id=principal_id,
            label=label,
            expires_in_days=args.expires_in_days,
            actor_id=principal_id,
            actor_role="owner",
            audit_log=audit,
        )
        print(json.dumps({
            "tenant_id": tenant_id,
            "principal_id": principal_id,
            "email": email,
            "credential_id": issued["credential_id"],
            "label": issued["label"],
            "expires_at": issued["expires_at"],
            "tenant_header": tenant_id,
            "api_token_once": issued["api_token_once"],
        }, indent=2))
        return 0
    except SystemExit:
        raise
    except Exception as exc:
        # Never include the token, DSN, pepper, or database error text.
        print(f"Owner credential issuance failed: {type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
