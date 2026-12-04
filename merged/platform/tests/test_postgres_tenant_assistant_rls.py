"""Live PostgreSQL RLS tests for tenant assistant conversation isolation.

Set OMNIS_TEST_DATABASE_URL to a disposable PostgreSQL database. This suite
applies the platform migrations and uses a non-superuser, non-BYPASSRLS role.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

DSN = os.environ.get("OMNIS_TEST_DATABASE_URL", "").strip()


def _apply_migration(db, migration_dir: Path, name: str) -> None:
    """Run migration 004's concurrent index build as a separate autocommit statement."""
    script = (migration_dir / name).read_text(encoding="utf-8")
    if name == "004_evidence_idempotency.sql":
        marker = "CREATE UNIQUE INDEX CONCURRENTLY"
        if script.count(marker) != 1:
            raise RuntimeError("migration 004 must contain exactly one concurrent unique-index statement")
        schema_change, index_build = script.split(marker, 1)
        db.execute(schema_change)
        db.execute(marker + index_build)
        return
    db.execute(script)
TEST_ROLE = "omnis_tenant_assistant_rls_test"
MIGRATIONS = (
    "001_evidence_and_audit.sql",
    "002_ledger_immutability.sql",
    "003_audit_event_canonical_payload.sql",
    "004_evidence_idempotency.sql",
    "005_case_insensitive_source_uri.sql",
    "006_tenant_identity.sql",
    "007_tenant_evidence.sql",
    "008_identity_row_security.sql",
    "009_tenant_bound_credentials.sql",
    "010_tenant_audit.sql",
    "011_tenant_decision_rules.sql",
    "012_tenant_assistant_conversations.sql",
    "013_tenant_usage_metering.sql",
    "014_tenant_usage_policy_member_reads.sql",
    "015_tenant_audit_active_actor.sql",
    "016_tenant_evidence_and_rules_active_actor.sql",
    "017_tenant_lifecycle_storage_rls.sql",
    "018_tenant_engineering_jobs.sql",
    "019_tenant_engineering_validation_evidence.sql",
    "020_engineering_validation_parent_lock.sql",
    "021_tenant_validation_nonce_registry.sql",
    "022_verified_validation_attempt_idempotency.sql",
    "023_tenant_validation_dispatch_ledger.sql",
    "024_validation_dispatch_proposed_job_guard.sql",
    "025_validation_dispatch_role_authority.sql",
    "026_postgres_validation_queue.sql",
    "027_approval_requires_passed_validation.sql",
)


@pytest.fixture(scope="session")
def assistant_rls_dsn():
    if not DSN:
        pytest.skip("OMNIS_TEST_DATABASE_URL is not configured")
    psycopg = pytest.importorskip("psycopg")
    migration_dir = Path(__file__).resolve().parents[1] / "migrations"
    with psycopg.connect(DSN, autocommit=True) as db:
        for name in MIGRATIONS:
            _apply_migration(db, migration_dir, name)
        db.execute(
            f"""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{TEST_ROLE}') THEN
                    CREATE ROLE {TEST_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS;
                END IF;
            END
            $$;
            """
        )
        db.execute(f"GRANT USAGE ON SCHEMA omnis TO {TEST_ROLE}")
        db.execute(
            f"GRANT SELECT, INSERT, UPDATE ON "
            f"omnis.tenant_assistant_conversation, omnis.tenant_assistant_message TO {TEST_ROLE}"
        )
        db.execute(
            f"GRANT SELECT ON omnis.tenant, omnis.principal, omnis.tenant_membership TO {TEST_ROLE}"
        )
        db.execute(f"GRANT SELECT, INSERT ON omnis.tenant_audit_event TO {TEST_ROLE}")
        db.execute(f"GRANT SELECT, INSERT ON omnis.tenant_evidence TO {TEST_ROLE}")
        db.execute(f"GRANT USAGE, SELECT ON SEQUENCE omnis.tenant_evidence_sequence_seq TO {TEST_ROLE}")
        db.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON omnis.tenant_decision_rule TO {TEST_ROLE}")
        db.execute(f"GRANT SELECT ON omnis.api_credential TO {TEST_ROLE}")
        db.execute(f"GRANT UPDATE (revoked_at) ON omnis.api_credential TO {TEST_ROLE}")
        db.execute(f"GRANT SELECT, INSERT, UPDATE ON omnis.tenant_usage_minute TO {TEST_ROLE}")
        db.execute(f"GRANT SELECT, INSERT ON omnis.tenant_usage_event TO {TEST_ROLE}")
        db.execute(f"GRANT SELECT, INSERT, UPDATE ON omnis.tenant_engineering_job TO {TEST_ROLE}")
        db.execute(f"GRANT SELECT, INSERT ON omnis.tenant_engineering_validation TO {TEST_ROLE}")
        db.execute(f"GRANT SELECT, INSERT ON omnis.tenant_validation_nonce TO {TEST_ROLE}")
        db.execute(f"GRANT UPDATE (consumed_at) ON omnis.tenant_validation_nonce TO {TEST_ROLE}")
        db.execute(f"GRANT EXECUTE ON FUNCTION omnis.consume_tenant_validation_nonce(UUID, UUID, TEXT, TEXT) TO {TEST_ROLE}")
        db.execute(f"GRANT SELECT ON omnis.tenant_usage_policy TO {TEST_ROLE}")
        db.execute(f"GRANT EXECUTE ON FUNCTION omnis.has_active_validation_dispatch(UUID, UUID) TO {TEST_ROLE}")
    return DSN


def _seed_two_tenants(dsn: str, marker: str):
    import psycopg

    tenant_a, tenant_b = uuid4(), uuid4()
    actor_a, actor_b = uuid4(), uuid4()
    conversation_a, conversation_b = uuid4(), uuid4()
    with psycopg.connect(dsn) as db:
        for tenant_id, slug in ((tenant_a, "assistant-a-"), (tenant_b, "assistant-b-")):
            db.execute(
                "INSERT INTO omnis.tenant (tenant_id, slug, display_name) VALUES (%s, %s, %s)",
                (tenant_id, slug + marker[:20], slug + "test"),
            )
        for principal_id, suffix in ((actor_a, "a"), (actor_b, "b")):
            db.execute(
                "INSERT INTO omnis.principal (principal_id, email, display_name) VALUES (%s, %s, %s)",
                (principal_id, f"assistant-{suffix}-{marker}@example.test", suffix),
            )
        db.execute(
            """
            INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status)
            VALUES (%s, %s, 'owner', 'active'), (%s, %s, 'owner', 'active')
            """,
            (tenant_a, actor_a, tenant_b, actor_b),
        )
        db.execute(
            """
            INSERT INTO omnis.tenant_assistant_conversation
                (tenant_id, conversation_id, created_by, title, message_count)
            VALUES (%s, %s, %s, 'Tenant A private thread', 2),
                   (%s, %s, %s, 'Tenant B private thread', 2)
            """,
            (tenant_a, conversation_a, actor_a, tenant_b, conversation_b, actor_b),
        )
        db.execute(
            """
            INSERT INTO omnis.tenant_assistant_message
                (tenant_id, conversation_id, message_index, role, content, actor_id)
            VALUES (%s, %s, 1, 'user', 'A private question', %s),
                   (%s, %s, 2, 'assistant', 'A private answer', NULL),
                   (%s, %s, 1, 'user', 'B private question', %s),
                   (%s, %s, 2, 'assistant', 'B private answer', NULL)
            """,
            (tenant_a, conversation_a, actor_a,
             tenant_a, conversation_a,
             tenant_b, conversation_b, actor_b,
             tenant_b, conversation_b),
        )
    return tuple(map(str, (tenant_a, actor_a, conversation_a, tenant_b, actor_b, conversation_b)))


def _runtime_connection(dsn: str):
    import psycopg

    db = psycopg.connect(dsn)
    db.execute(f"SET ROLE {TEST_ROLE}")
    return db


def _runtime_dict_connection(dsn: str):
    import psycopg
    from psycopg.rows import dict_row

    db = psycopg.connect(dsn, row_factory=dict_row)
    db.execute(f"SET ROLE {TEST_ROLE}")
    return db


def test_assistant_storage_adapters_cannot_read_another_tenants_conversation(assistant_rls_dsn):
    from omnis.tenant_assistant import TenantAssistantStore, TenantConversationError

    marker = uuid4().hex
    tenant_a, actor_a, conversation_a, tenant_b, actor_b, conversation_b = (
        _seed_two_tenants(assistant_rls_dsn, marker)
    )
    store = TenantAssistantStore(
        assistant_rls_dsn,
        connect_factory=lambda: _runtime_dict_connection(assistant_rls_dsn),
    )

    listed = store.list(tenant_a, actor_a)
    assert [item["conversation_id"] for item in listed] == [conversation_a]

    metadata, messages = store.history(tenant_a, actor_a, conversation_a)
    assert metadata["conversation_id"] == conversation_a
    assert messages == [
        {"role": "user", "content": "A private question"},
        {"role": "assistant", "content": "A private answer"},
    ]

    with pytest.raises(TenantConversationError, match="not found"):
        store.history(tenant_a, actor_a, conversation_b)

    # Even an explicit predicate naming tenant B cannot bypass tenant A's RLS context.
    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_a,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (actor_a,))
        assert db.execute(
            "SELECT conversation_id FROM omnis.tenant_assistant_conversation "
            "WHERE tenant_id = %s AND conversation_id = %s",
            (tenant_b, conversation_b),
        ).fetchall() == []
        assert db.execute(
            "SELECT content FROM omnis.tenant_assistant_message "
            "WHERE tenant_id = %s AND conversation_id = %s",
            (tenant_b, conversation_b),
        ).fetchall() == []


def test_assistant_rls_requires_active_membership_and_matching_tenant_context(assistant_rls_dsn):
    import psycopg

    marker = uuid4().hex
    tenant_a, actor_a, conversation_a, _, _, _ = _seed_two_tenants(assistant_rls_dsn, marker)
    suspended_actor = str(uuid4())
    with psycopg.connect(assistant_rls_dsn) as db:
        db.execute(
            "INSERT INTO omnis.principal (principal_id, email, display_name) VALUES (%s, %s, %s)",
            (suspended_actor, f"suspended-{marker}@example.test", "Suspended member"),
        )
        db.execute(
            """
            INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status)
            VALUES (%s, %s, 'reader', 'suspended')
            """,
            (tenant_a, suspended_actor),
        )

    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_a,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (suspended_actor,))
        assert db.execute(
            "SELECT conversation_id FROM omnis.tenant_assistant_conversation WHERE tenant_id = %s",
            (tenant_a,),
        ).fetchall() == []

    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (str(uuid4()),))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (actor_a,))
        assert db.execute(
            "SELECT conversation_id FROM omnis.tenant_assistant_conversation "
            "WHERE tenant_id = %s AND conversation_id = %s",
            (tenant_a, conversation_a),
        ).fetchall() == []


def test_assistant_tables_keep_forced_rls(assistant_rls_dsn):
    import psycopg

    with psycopg.connect(assistant_rls_dsn) as db:
        flags = db.execute(
            """
            SELECT relname, relrowsecurity, relforcerowsecurity
            FROM pg_class
            WHERE oid IN (
                'omnis.tenant_assistant_conversation'::regclass,
                'omnis.tenant_assistant_message'::regclass
            )
            ORDER BY relname
            """
        ).fetchall()
        assert flags == [
            ("tenant_assistant_conversation", True, True),
            ("tenant_assistant_message", True, True),
        ]

def test_tenant_audit_inserts_require_matching_active_actor_and_tenant(assistant_rls_dsn):
    import psycopg
    from omnis.postgres_tenant_audit import PostgresTenantAuditLog

    marker = uuid4().hex
    tenant_a, actor_a, _, tenant_b, actor_b, _ = _seed_two_tenants(assistant_rls_dsn, marker)
    suspended_actor, disabled_actor, spoofed_actor = uuid4(), uuid4(), uuid4()
    suspended_tenant, suspended_tenant_actor = uuid4(), uuid4()

    with psycopg.connect(assistant_rls_dsn) as db:
        db.execute(
            "INSERT INTO omnis.principal (principal_id, email, display_name) VALUES (%s, %s, %s)",
            (suspended_actor, f"audit-suspended-{marker}@example.test", "Suspended actor"),
        )
        db.execute(
            "INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status) "
            "VALUES (%s, %s, 'reader', 'suspended')",
            (tenant_a, suspended_actor),
        )
        db.execute(
            "INSERT INTO omnis.principal (principal_id, email, display_name, status) "
            "VALUES (%s, %s, %s, 'disabled')",
            (disabled_actor, f"audit-disabled-{marker}@example.test", "Disabled actor"),
        )
        db.execute(
            "INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status) "
            "VALUES (%s, %s, 'reader', 'active')",
            (tenant_a, disabled_actor),
        )
        db.execute(
            "INSERT INTO omnis.principal (principal_id, email, display_name) VALUES (%s, %s, %s)",
            (spoofed_actor, f"audit-spoofed-{marker}@example.test", "Alternate active actor"),
        )
        db.execute(
            "INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status) "
            "VALUES (%s, %s, 'reader', 'active')",
            (tenant_a, spoofed_actor),
        )
        db.execute(
            "INSERT INTO omnis.tenant (tenant_id, slug, display_name, status) "
            "VALUES (%s, %s, %s, 'suspended')",
            (suspended_tenant, "audit-suspended-" + marker[:20], "Suspended audit tenant"),
        )
        db.execute(
            "INSERT INTO omnis.principal (principal_id, email, display_name) VALUES (%s, %s, %s)",
            (suspended_tenant_actor, f"audit-tenant-actor-{marker}@example.test", "Tenant actor"),
        )
        db.execute(
            "INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status) "
            "VALUES (%s, %s, 'owner', 'active')",
            (suspended_tenant, suspended_tenant_actor),
        )

    audit = PostgresTenantAuditLog(
        assistant_rls_dsn,
        connect_factory=lambda: _runtime_dict_connection(assistant_rls_dsn),
    )
    accepted = audit.record(
        "tenant.audit.accepted", {"tenant_id": tenant_a}, actor=actor_a
    )
    assert accepted["actor"] == actor_a

    # A caller cannot forge another active member as the event actor.
    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_a,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (actor_a,))
        with pytest.raises(psycopg.Error):
            db.execute(
                """INSERT INTO omnis.tenant_audit_event
                   (tenant_id, event_index, occurred_at, actor, event_type, payload,
                    previous_hash, event_hash, event_json)
                   VALUES (%s, 999999, now(), %s, 'tenant.audit.spoofed', '{}'::jsonb,
                           %s, %s, '{}')""",
                (tenant_a, spoofed_actor, "0" * 64, "f" * 64),
            )

    # A principal from tenant B cannot write into tenant A's chain.
    with pytest.raises(psycopg.Error):
        audit.record("tenant.audit.cross_tenant", {"tenant_id": tenant_a}, actor=actor_b)

    # Membership suspension, principal disablement, and tenant suspension
    # each invalidate the database-level INSERT policy.
    with pytest.raises(psycopg.Error):
        audit.record("tenant.audit.suspended_member", {"tenant_id": tenant_a},
                     actor=str(suspended_actor))
    with pytest.raises(psycopg.Error):
        audit.record("tenant.audit.disabled_principal", {"tenant_id": tenant_a},
                     actor=str(disabled_actor))
    with pytest.raises(psycopg.Error):
        audit.record("tenant.audit.suspended_tenant", {"tenant_id": str(suspended_tenant)},
                     actor=str(suspended_tenant_actor))


def _attempt_tenant_evidence_insert(dsn, tenant_id, principal_id, submitted_by):
    with _runtime_connection(dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_id,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (principal_id,))
        db.execute(
            """INSERT INTO omnis.tenant_evidence
               (tenant_id, source_uri, content_sha256, acquired_at, acquisition_method,
                declared_license, submitted_by, record_json, previous_hash, record_hash)
               VALUES (%s, 'https://example.test/evidence', %s, now(), 'integration-test',
                       'unknown', %s, '{}'::jsonb, %s, %s)""",
            (tenant_id, "a" * 64, submitted_by, "0" * 64, "f" * 64),
        )


def _attempt_tenant_rule_insert(dsn, tenant_id, principal_id, updated_by):
    with _runtime_connection(dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_id,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (principal_id,))
        row = db.execute(
            """INSERT INTO omnis.tenant_decision_rule
               (tenant_id, name, field, comparison, value, action, priority, created_by, updated_by)
               VALUES (%s, %s, 'risk_score', '>=', '80'::jsonb, 'review', 10, %s, %s)
               RETURNING rule_id""",
            (tenant_id, "rule-" + uuid4().hex[:12], updated_by, updated_by),
        ).fetchone()
        return str(row[0])


def _attempt_tenant_rule_delete(dsn, tenant_id, principal_id, rule_id):
    import psycopg

    # The restricted role must not delete a row outside its active membership.
    with _runtime_connection(dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_id,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (principal_id,))
        db.execute(
            "DELETE FROM omnis.tenant_decision_rule WHERE tenant_id = %s AND rule_id = %s",
            (tenant_id, rule_id),
        )

    # Verify persistence with the fixture's privileged connection, outside the RLS scope.
    with psycopg.connect(dsn) as db:
        return db.execute(
            "SELECT count(*) FROM omnis.tenant_decision_rule WHERE tenant_id = %s AND rule_id = %s",
            (tenant_id, rule_id),
        ).fetchone()[0]

def test_tenant_evidence_writes_require_matching_active_actor(assistant_rls_dsn):
    import psycopg

    marker = uuid4().hex
    tenant_a, actor_a, _, tenant_b, actor_b, _ = _seed_two_tenants(assistant_rls_dsn, marker)
    suspended_actor, disabled_actor, spoofed_actor = uuid4(), uuid4(), uuid4()
    with psycopg.connect(assistant_rls_dsn) as db:
        db.execute("INSERT INTO omnis.principal (principal_id, email, display_name) VALUES (%s, %s, %s)",
                   (suspended_actor, f"evidence-suspended-{marker}@example.test", "Suspended"))
        db.execute("INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status) VALUES (%s, %s, 'reader', 'suspended')",
                   (tenant_a, suspended_actor))
        db.execute("INSERT INTO omnis.principal (principal_id, email, display_name, status) VALUES (%s, %s, %s, 'disabled')",
                   (disabled_actor, f"evidence-disabled-{marker}@example.test", "Disabled"))
        db.execute("INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status) VALUES (%s, %s, 'reader', 'active')",
                   (tenant_a, disabled_actor))
        db.execute("INSERT INTO omnis.principal (principal_id, email, display_name) VALUES (%s, %s, %s)",
                   (spoofed_actor, f"evidence-spoof-{marker}@example.test", "Spoof target"))
        db.execute("INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status) VALUES (%s, %s, 'reader', 'active')",
                   (tenant_a, spoofed_actor))

    _attempt_tenant_evidence_insert(assistant_rls_dsn, tenant_a, actor_a, actor_a)
    for principal, submitted in ((actor_a, spoofed_actor), (actor_b, actor_b),
                                 (suspended_actor, suspended_actor), (disabled_actor, disabled_actor)):
        with pytest.raises(psycopg.Error):
            _attempt_tenant_evidence_insert(assistant_rls_dsn, tenant_a, principal, submitted)


def test_tenant_decision_rule_writes_require_matching_active_actor(assistant_rls_dsn):
    import psycopg

    marker = uuid4().hex
    tenant_a, actor_a, _, tenant_b, actor_b, _ = _seed_two_tenants(assistant_rls_dsn, marker)
    suspended_actor, disabled_actor = uuid4(), uuid4()
    with psycopg.connect(assistant_rls_dsn) as db:
        db.execute("INSERT INTO omnis.principal (principal_id, email, display_name) VALUES (%s, %s, %s)",
                   (suspended_actor, f"rule-suspended-{marker}@example.test", "Suspended"))
        db.execute("INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status) VALUES (%s, %s, 'reader', 'suspended')",
                   (tenant_a, suspended_actor))
        db.execute("INSERT INTO omnis.principal (principal_id, email, display_name, status) VALUES (%s, %s, %s, 'disabled')",
                   (disabled_actor, f"rule-disabled-{marker}@example.test", "Disabled"))
        db.execute("INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status) VALUES (%s, %s, 'reader', 'active')",
                   (tenant_a, disabled_actor))

    rule_id = _attempt_tenant_rule_insert(assistant_rls_dsn, tenant_a, actor_a, actor_a)
    for principal, attributed in ((actor_a, actor_b), (actor_b, actor_b),
                                  (suspended_actor, suspended_actor), (disabled_actor, disabled_actor)):
        with pytest.raises(psycopg.Error):
            _attempt_tenant_rule_insert(assistant_rls_dsn, tenant_a, principal, attributed)

    # DELETE has its own actor-aware USING policy; tenant context alone is insufficient.
    assert _attempt_tenant_rule_delete(assistant_rls_dsn, tenant_a, actor_b, rule_id) == 1
    assert _attempt_tenant_rule_delete(assistant_rls_dsn, tenant_a, suspended_actor, rule_id) == 1
    assert _attempt_tenant_rule_delete(assistant_rls_dsn, tenant_a, disabled_actor, rule_id) == 1
    assert _attempt_tenant_rule_delete(assistant_rls_dsn, tenant_a, actor_a, rule_id) == 0


def test_assistant_usage_and_credentials_fail_closed_on_lifecycle(assistant_rls_dsn):
    import psycopg

    marker = uuid4().hex
    tenant_a, actor_a, conversation_a, _, _, _ = _seed_two_tenants(assistant_rls_dsn, marker)
    disabled_actor, suspended_actor = uuid4(), uuid4()
    suspended_tenant, suspended_tenant_actor = uuid4(), uuid4()
    with psycopg.connect(assistant_rls_dsn) as db:
        db.execute("INSERT INTO omnis.principal (principal_id, email, display_name, status) VALUES (%s, %s, %s, 'disabled')",
                   (disabled_actor, f"lifecycle-disabled-{marker}@example.test", "Disabled"))
        db.execute("INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status) VALUES (%s, %s, 'reader', 'active')",
                   (tenant_a, disabled_actor))
        db.execute("INSERT INTO omnis.principal (principal_id, email, display_name) VALUES (%s, %s, %s)",
                   (suspended_actor, f"lifecycle-suspended-{marker}@example.test", "Suspended"))
        db.execute("INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status) VALUES (%s, %s, 'reader', 'suspended')",
                   (tenant_a, suspended_actor))
        db.execute("INSERT INTO omnis.tenant (tenant_id, slug, display_name, status) VALUES (%s, %s, %s, 'suspended')",
                   (suspended_tenant, "lifecycle-" + marker[:20], "Suspended tenant"))
        db.execute("INSERT INTO omnis.principal (principal_id, email, display_name) VALUES (%s, %s, %s)",
                   (suspended_tenant_actor, f"lifecycle-tenant-{marker}@example.test", "Tenant actor"))
        db.execute("INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status) VALUES (%s, %s, 'owner', 'active')",
                   (suspended_tenant, suspended_tenant_actor))
        db.execute("INSERT INTO omnis.tenant_assistant_conversation (tenant_id, created_by, title) VALUES (%s, %s, 'Suspended tenant thread')",
                   (suspended_tenant, suspended_tenant_actor))
        db.execute("INSERT INTO omnis.tenant_usage_policy (tenant_id, monthly_request_limit, updated_by) VALUES (%s, 12, %s)",
                   (tenant_a, actor_a))
        db.execute("INSERT INTO omnis.tenant_usage_event (tenant_id, principal_id, operation, outcome) VALUES (%s, %s, 'assistant.message', 'accepted')",
                   (tenant_a, actor_a))
        db.execute("INSERT INTO omnis.api_credential (tenant_id, principal_id, token_prefix, token_digest, label) VALUES "
                   "(%s, %s, 'omnis_live_test', %s, 'active actor'), "
                   "(%s, %s, 'omnis_live_test', %s, 'suspended member'), "
                   "(%s, %s, 'omnis_live_test', %s, 'disabled principal')",
                   (tenant_a, actor_a, "a"*64, tenant_a, suspended_actor, "b"*64,
                    tenant_a, disabled_actor, "c"*64))

    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_a,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (actor_a,))
        visible_conversations = db.execute(
            "SELECT conversation_id FROM omnis.tenant_assistant_conversation WHERE tenant_id = %s",
            (tenant_a,),
        ).fetchall()
        assert len(visible_conversations) == 1
        assert str(visible_conversations[0][0]) == conversation_a
        assert db.execute("SELECT monthly_request_limit FROM omnis.tenant_usage_policy WHERE tenant_id = %s",
                          (tenant_a,)).fetchall() == [(12,)]
        assert db.execute("SELECT operation FROM omnis.tenant_usage_event WHERE tenant_id = %s",
                          (tenant_a,)).fetchall() == [("assistant.message",)]
        credential_principals = {str(row[0]) for row in db.execute(
            "SELECT principal_id FROM omnis.api_credential WHERE tenant_id = %s", (tenant_a,)).fetchall()}
        assert credential_principals == {str(actor_a), str(suspended_actor), str(disabled_actor)}
        revoked = db.execute(
            "UPDATE omnis.api_credential SET revoked_at = now() "
            "WHERE tenant_id = %s AND principal_id = %s AND revoked_at IS NULL RETURNING credential_id",
            (tenant_a, suspended_actor),
        ).fetchall()
        assert len(revoked) == 1

    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_a,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (str(disabled_actor),))
        assert db.execute("SELECT conversation_id FROM omnis.tenant_assistant_conversation WHERE tenant_id = %s",
                          (tenant_a,)).fetchall() == []
        assert db.execute("SELECT monthly_request_limit FROM omnis.tenant_usage_policy WHERE tenant_id = %s",
                          (tenant_a,)).fetchall() == []
        assert db.execute("SELECT usage_id FROM omnis.tenant_usage_event WHERE tenant_id = %s",
                          (tenant_a,)).fetchall() == []
        assert db.execute("SELECT credential_id FROM omnis.api_credential WHERE tenant_id = %s AND principal_id = %s",
                          (tenant_a, disabled_actor)).fetchall() == []
        with pytest.raises(psycopg.Error):
            db.execute("INSERT INTO omnis.tenant_assistant_conversation (tenant_id, created_by, title) VALUES (%s, %s, 'blocked')",
                       (tenant_a, disabled_actor))
        with pytest.raises(psycopg.Error):
            db.execute("INSERT INTO omnis.tenant_usage_event (tenant_id, principal_id, operation, outcome) VALUES (%s, %s, 'spoof', 'accepted')",
                       (tenant_a, actor_a))

    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (suspended_tenant,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (suspended_tenant_actor,))
        assert db.execute("SELECT conversation_id FROM omnis.tenant_assistant_conversation WHERE tenant_id = %s",
                          (suspended_tenant,)).fetchall() == []



def test_engineering_job_ledger_is_tenant_scoped_and_forces_rls(assistant_rls_dsn):
    import psycopg

    marker = uuid4().hex
    tenant_a, actor_a, _, tenant_b, actor_b, _ = _seed_two_tenants(assistant_rls_dsn, marker)
    job_a, job_b = uuid4(), uuid4()
    proposal = {"title": "A", "objective": "A tenant proposal", "repository": "owner/repo",
                "base_ref": "main", "plan": ["inspect"], "patch": ""}
    import hashlib
    import json
    digest = hashlib.sha256(json.dumps(
        proposal, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")).hexdigest()
    with psycopg.connect(assistant_rls_dsn) as db:
        db.execute(
            """INSERT INTO omnis.tenant_engineering_job
               (tenant_id, job_id, proposal, proposal_sha256, created_by)
               VALUES (%s, %s, %s::jsonb, %s, %s), (%s, %s, %s::jsonb, %s, %s)""",
            (tenant_a, job_a, json.dumps(proposal), digest, actor_a,
             tenant_b, job_b, json.dumps(proposal), digest, actor_b),
        )

    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_a,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (actor_a,))
        rows = db.execute(
            "SELECT job_id FROM omnis.tenant_engineering_job ORDER BY job_id"
        ).fetchall()
        assert rows == [(job_a,)]
        hidden = db.execute(
            "UPDATE omnis.tenant_engineering_job SET status='approved', decided_by=%s, "
            "decided_at=now(), decision_note='not authorized' WHERE tenant_id=%s AND job_id=%s "
            "RETURNING job_id",
            (actor_a, tenant_b, job_b),
        ).fetchall()
        assert hidden == []

    from omnis.engineering_jobs import EngineeringJobError, EngineeringJobStore
    from omnis.postgres_tenant_audit import PostgresTenantAuditLog

    connect = lambda: _runtime_dict_connection(assistant_rls_dsn)
    store = EngineeringJobStore(assistant_rls_dsn, connect_factory=connect)
    audit = PostgresTenantAuditLog(assistant_rls_dsn, connect_factory=connect)
    visible = store.get(str(tenant_a), str(actor_a), str(job_a))
    assert visible["job_id"] == str(job_a)
    assert visible["proposal_sha256"] == digest
    with pytest.raises(EngineeringJobError, match="not found"):
        store.get(str(tenant_a), str(actor_a), str(job_b))

    created = store.create(str(tenant_a), str(actor_a), proposal, audit)
    assert created["status"] == "proposed"
    # Approval is gated on passed validation evidence (migration 027); no evidence exists here.
    with pytest.raises(EngineeringJobError, match="approval requires passed validation evidence"):
        store.decide(str(tenant_a), str(actor_a), created["job_id"],
                     "approved", "Reviewed and accepted", audit)
    decided = store.decide(str(tenant_a), str(actor_a), created["job_id"],
                           "rejected", "Reviewed and rejected", audit)
    assert decided["status"] == "rejected"
    assert decided["decided_by"] == str(actor_a)
    # FOR UPDATE applies the decide UPDATE policy (status='proposed'), so a decided job is
    # invisible to a second decision: blocked by RLS, reported as not found.
    with pytest.raises(EngineeringJobError, match="not found"):
        store.decide(str(tenant_a), str(actor_a), created["job_id"],
                     "rejected", "Second decision blocked", audit)

    with psycopg.connect(assistant_rls_dsn) as db:
        flags = db.execute(
            """SELECT relrowsecurity, relforcerowsecurity
               FROM pg_class WHERE oid='omnis.tenant_engineering_job'::regclass"""
        ).fetchone()
        assert flags == (True, True)


def test_engineering_validation_evidence_is_append_only_and_tenant_scoped(assistant_rls_dsn):
    import hashlib
    import json
    import psycopg

    marker = uuid4().hex
    tenant_a, actor_a, _, tenant_b, actor_b, _ = _seed_two_tenants(assistant_rls_dsn, marker)
    job_a, job_b = uuid4(), uuid4()
    proposal = {"title": "A", "objective": "A tenant proposal", "repository": "owner/repo",
                "base_ref": "main", "plan": ["inspect"], "patch": "diff --git a/a b/a"}
    proposal_digest = hashlib.sha256(json.dumps(
        proposal, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")).hexdigest()
    patch_digest = hashlib.sha256(proposal["patch"].encode("utf-8")).hexdigest()
    report = {"tests": {"passed": 12, "failed": 0}, "security": {"findings": []}}
    # Match the database's canonical JSONB text representation, which the
    # INSERT trigger independently hashes before accepting the evidence.
    with psycopg.connect(assistant_rls_dsn) as db:
        report_digest = db.execute(
            "SELECT encode(public.digest(convert_to(%s::jsonb::text, 'UTF8'), 'sha256'), 'hex')",
            (json.dumps(report),),
        ).fetchone()[0]

    with psycopg.connect(assistant_rls_dsn) as db:
        db.execute(
            """INSERT INTO omnis.tenant_engineering_job
               (tenant_id, job_id, proposal, proposal_sha256, created_by)
               VALUES (%s, %s, %s::jsonb, %s, %s), (%s, %s, %s::jsonb, %s, %s)""",
            (tenant_a, job_a, json.dumps(proposal), proposal_digest, actor_a,
             tenant_b, job_b, json.dumps(proposal), proposal_digest, actor_b),
        )

    values = (tenant_a, job_a, proposal_digest, patch_digest, "passed",
              "worker-test-01", "test-runner/1", actor_a, report, report_digest)
    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_a,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (actor_a,))
        db.execute(
            """INSERT INTO omnis.tenant_engineering_validation
               (tenant_id, job_id, proposal_sha256, patch_sha256, status, runner_id,
                runner_version, actor_id, started_at, completed_at, report, report_sha256)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now(), now(), %s::jsonb, %s)""",
            (*values[:8], json.dumps(report), report_digest),
        )
        visible = db.execute(
            "SELECT job_id, proposal_sha256, patch_sha256 FROM omnis.tenant_engineering_validation"
        ).fetchall()
        assert visible == [(job_a, proposal_digest, patch_digest)]

        with pytest.raises(psycopg.Error):
            with db.transaction():
                db.execute(
                    """INSERT INTO omnis.tenant_engineering_validation
                       (tenant_id, job_id, proposal_sha256, patch_sha256, status, runner_id,
                        runner_version, actor_id, started_at, completed_at, report, report_sha256)
                       VALUES (%s, %s, %s, %s, 'passed', 'worker-test-01', 'test-runner/1',
                               %s, now(), now(), '{}'::jsonb, %s)""",
                    (tenant_a, job_a, "f" * 64, patch_digest, actor_a, report_digest),
                )
        with pytest.raises(psycopg.Error, match="patch digest"):
            with db.transaction():
                db.execute(
                    """INSERT INTO omnis.tenant_engineering_validation
                       (tenant_id, job_id, proposal_sha256, patch_sha256, status, runner_id,
                        runner_version, actor_id, started_at, completed_at, report, report_sha256)
                       VALUES (%s, %s, %s, %s, 'passed', 'worker-test-01', 'test-runner/1',
                               %s, now(), now(), %s::jsonb, %s)""",
                    (tenant_a, job_a, proposal_digest, "f" * 64, actor_a,
                     json.dumps(report), report_digest),
                )
        with pytest.raises(psycopg.Error, match="report digest"):
            with db.transaction():
                db.execute(
                    """INSERT INTO omnis.tenant_engineering_validation
                       (tenant_id, job_id, proposal_sha256, patch_sha256, status, runner_id,
                        runner_version, actor_id, started_at, completed_at, report, report_sha256)
                       VALUES (%s, %s, %s, %s, 'passed', 'worker-test-01', 'test-runner/1',
                               %s, now(), now(), %s::jsonb, %s)""",
                    (tenant_a, job_a, proposal_digest, patch_digest, actor_a,
                     json.dumps(report), "e" * 64),
                )

        validation_id = db.execute(
            "SELECT validation_id FROM omnis.tenant_engineering_validation"
        ).fetchone()[0]
        with pytest.raises(psycopg.Error):
            with db.transaction():
                db.execute(
                    "UPDATE omnis.tenant_engineering_validation SET status='failed' WHERE validation_id=%s",
                    (validation_id,),
                )
        with pytest.raises(psycopg.Error):
            with db.transaction():
                db.execute(
                    "DELETE FROM omnis.tenant_engineering_validation WHERE validation_id=%s",
                    (validation_id,),
                )

    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_b,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (actor_b,))
        assert db.execute("SELECT validation_id FROM omnis.tenant_engineering_validation").fetchall() == []

    # The privileged migration connection cannot rewrite or erase an inserted
    # evidence record either: the trigger enforces append-only semantics independently
    # of runtime grants.
    with psycopg.connect(assistant_rls_dsn) as db:
        with pytest.raises(psycopg.Error, match="append-only"):
            with db.transaction():
                db.execute(
                    "UPDATE omnis.tenant_engineering_validation SET status='failed' WHERE tenant_id=%s",
                    (tenant_a,),
                )
        with pytest.raises(psycopg.Error, match="append-only"):
            with db.transaction():
                db.execute(
                    "DELETE FROM omnis.tenant_engineering_validation WHERE tenant_id=%s",
                    (tenant_a,),
                )

 
def test_validation_nonce_is_tenant_scoped_atomic_and_one_time(assistant_rls_dsn):
    import hashlib

    marker = uuid4().hex
    tenant_a, actor_a, _, tenant_b, actor_b, _ = _seed_two_tenants(
        assistant_rls_dsn, marker
    )
    attempt_id = str(uuid4())
    audience = "omnis-validation-collector"
    raw_nonce = uuid4().hex + uuid4().hex
    nonce_digest = hashlib.sha256(raw_nonce.encode("ascii")).hexdigest()

    # Scheduler provisions only the digest, bound to tenant, attempt, and audience.
    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_a,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (actor_a,))
        db.execute(
            """INSERT INTO omnis.tenant_validation_nonce
               (nonce_sha256, tenant_id, attempt_id, audience, expires_at)
               VALUES (%s, %s, %s, %s, now() + interval '5 minutes')""",
            (nonce_digest, tenant_a, attempt_id, audience),
        )

    # Collector can consume the capability exactly once.
    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_a,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (actor_a,))
        assert db.execute(
            "SELECT omnis.consume_tenant_validation_nonce(%s, %s, %s, %s)",
            (tenant_a, attempt_id, audience, nonce_digest),
        ).fetchone()[0] is True
        assert db.execute(
            "SELECT omnis.consume_tenant_validation_nonce(%s, %s, %s, %s)",
            (tenant_a, attempt_id, audience, nonce_digest),
        ).fetchone()[0] is False

    # A different tenant, attempt, or audience cannot consume the same capability.
    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_b,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (actor_b,))
        assert db.execute(
            "SELECT omnis.consume_tenant_validation_nonce(%s, %s, %s, %s)",
            (tenant_a, attempt_id, audience, nonce_digest),
        ).fetchone()[0] is False

    # Expired nonces fail closed even if never consumed.
    expired_attempt = str(uuid4())
    expired_nonce = hashlib.sha256((raw_nonce + "expired").encode("ascii")).hexdigest()
    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_a,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (actor_a,))
        db.execute(
            """INSERT INTO omnis.tenant_validation_nonce
               (nonce_sha256, tenant_id, attempt_id, audience, issued_at, expires_at)
               VALUES (%s, %s, %s, %s, now() - interval '10 minutes', now() - interval '1 minute')""",
            (expired_nonce, tenant_a, expired_attempt, audience),
        )
        assert db.execute(
            "SELECT omnis.consume_tenant_validation_nonce(%s, %s, %s, %s)",
            (tenant_a, expired_attempt, audience, expired_nonce),
        ).fetchone()[0] is False


def test_validation_nonce_concurrent_replay_has_one_winner(assistant_rls_dsn):
    import hashlib

    marker = uuid4().hex
    tenant_id, actor_id, *_ = _seed_two_tenants(assistant_rls_dsn, marker)
    attempt_id = str(uuid4())
    audience = "omnis-validation-collector"
    nonce_digest = hashlib.sha256(uuid4().hex.encode("ascii")).hexdigest()

    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_id,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (actor_id,))
        db.execute(
            """INSERT INTO omnis.tenant_validation_nonce
               (nonce_sha256, tenant_id, attempt_id, audience, expires_at)
               VALUES (%s, %s, %s, %s, now() + interval '5 minutes')""",
            (nonce_digest, tenant_id, attempt_id, audience),
        )

    def consume(_):
        with _runtime_connection(assistant_rls_dsn) as db:
            db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_id,))
            db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (actor_id,))
            return db.execute(
                "SELECT omnis.consume_tenant_validation_nonce(%s, %s, %s, %s)",
                (tenant_id, attempt_id, audience, nonce_digest),
            ).fetchone()[0]

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(consume, range(8)))

    assert outcomes.count(True) == 1
    assert outcomes.count(False) == 7


def test_postgres_nonce_adapter_matches_signed_manifest_callback(assistant_rls_dsn):
    from datetime import datetime, timedelta, timezone
    from omnis.postgres_validation_nonce import PostgresValidationNonceRegistry

    marker = uuid4().hex
    tenant_id, actor_id, *_ = _seed_two_tenants(assistant_rls_dsn, marker)
    attempt_id = str(uuid4())
    audience = "omnis-validation-collector"
    nonce = uuid4().hex + uuid4().hex
    expiry = datetime.now(timezone.utc) + timedelta(minutes=5)

    registry = PostgresValidationNonceRegistry(
        assistant_rls_dsn,
        connect_factory=lambda: _runtime_dict_connection(assistant_rls_dsn),
    )
    registry.register(
        tenant_id=tenant_id,
        principal_id=actor_id,
        attempt_id=attempt_id,
        audience=audience,
        nonce=nonce,
        expires_at=expiry,
    )
    consume_nonce = registry.consumer(
        tenant_id=tenant_id,
        principal_id=actor_id,
        attempt_id=attempt_id,
        audience=audience,
    )

    # The signed expiry must match the scheduler's persisted expiry exactly.
    assert consume_nonce(nonce, expiry + timedelta(seconds=1)) is False
    assert consume_nonce(nonce, expiry) is True
    assert consume_nonce(nonce, expiry) is False

def test_usage_metering_is_tenant_scoped_and_actor_attributed(assistant_rls_dsn):
    """Usage rows must not leak across tenants or accept a spoofed principal."""
    import psycopg

    marker = uuid4().hex
    tenant_a, actor_a, _, tenant_b, actor_b, _ = _seed_two_tenants(assistant_rls_dsn, marker)

    with psycopg.connect(assistant_rls_dsn) as db:
        db.execute(
            "INSERT INTO omnis.tenant_usage_event "
            "(tenant_id, principal_id, operation, outcome) "
            "VALUES (%s, %s, 'tenant-a.seed', 'accepted'), "
            "(%s, %s, 'tenant-b.seed', 'accepted')",
            (tenant_a, actor_a, tenant_b, actor_b),
        )

    with _runtime_connection(assistant_rls_dsn) as db:
        db.execute("SELECT set_config('omnis.tenant_id', %s::text, true)", (tenant_a,))
        db.execute("SELECT set_config('omnis.principal_id', %s::text, true)", (actor_a,))

        assert db.execute(
            "SELECT operation FROM omnis.tenant_usage_event WHERE tenant_id = %s",
            (tenant_a,),
        ).fetchall() == [("tenant-a.seed",)]
        assert db.execute(
            "SELECT operation FROM omnis.tenant_usage_event WHERE tenant_id = %s",
            (tenant_b,),
        ).fetchall() == []

        # Tenant A's authenticated principal cannot insert into tenant B.
        with pytest.raises(psycopg.Error):
            db.execute(
                "INSERT INTO omnis.tenant_usage_event "
                "(tenant_id, principal_id, operation, outcome) "
                "VALUES (%s, %s, 'tenant-b.spoof', 'accepted')",
                (tenant_b, actor_b),
            )

        # Nor can that principal attribute an event to another member of A.
        with pytest.raises(psycopg.Error):
            db.execute(
                "INSERT INTO omnis.tenant_usage_event "
                "(tenant_id, principal_id, operation, outcome) "
                "VALUES (%s, %s, 'tenant-a.spoof', 'accepted')",
                (tenant_a, actor_b),
            )

        db.execute(
            "INSERT INTO omnis.tenant_usage_event "
            "(tenant_id, principal_id, operation, outcome) "
            "VALUES (%s, %s, 'tenant-a.accepted', 'accepted')",
            (tenant_a, actor_a),
        )
        assert db.execute(
            "SELECT operation FROM omnis.tenant_usage_event WHERE tenant_id = %s "
            "ORDER BY operation",
            (tenant_a,),
        ).fetchall() == [("tenant-a.accepted",), ("tenant-a.seed",)]

    with psycopg.connect(assistant_rls_dsn) as db:
        assert db.execute(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
            "WHERE oid = 'omnis.tenant_usage_event'::regclass"
        ).fetchone() == (True, True)
        assert db.execute(
            "SELECT has_table_privilege(%s, 'omnis.tenant_usage_event', 'UPDATE'), "
            "has_table_privilege(%s, 'omnis.tenant_usage_event', 'DELETE'), "
            "has_table_privilege(%s, 'omnis.tenant_usage_event', 'TRUNCATE')",
            (TEST_ROLE, TEST_ROLE, TEST_ROLE),
        ).fetchone() == (False, False, False)
