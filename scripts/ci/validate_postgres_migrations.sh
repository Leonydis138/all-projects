#!/usr/bin/env bash
# Apply every OMNIS PostgreSQL migration to a clean CI database.
# Each file runs in its own psql process: migration 004 uses CREATE INDEX
# CONCURRENTLY and must never execute inside a transaction block.
set -euo pipefail

: "${OMNIS_TEST_DATABASE_URL:?OMNIS_TEST_DATABASE_URL must point to a disposable clean PostgreSQL database}"
command -v psql >/dev/null 2>&1 || {
  echo "psql is required to validate PostgreSQL migrations" >&2
  exit 127
}

# Create isolated, non-login runtime roles so migration grants are tested
# without creating or storing deployment credentials in CI.
psql "$OMNIS_TEST_DATABASE_URL" -X -v ON_ERROR_STOP=1 <<'SQL'
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_app') THEN
    CREATE ROLE omnis_app NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_scheduler') THEN
    CREATE ROLE omnis_validation_scheduler NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_collector') THEN
    CREATE ROLE omnis_validation_collector NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_queue_consumer') THEN
    CREATE ROLE omnis_validation_queue_consumer NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_validation_artifact_service') THEN
    CREATE ROLE omnis_validation_artifact_service NOLOGIN NOSUPERUSER NOBYPASSRLS;
  END IF;
END
$$;
SQL

migration_dir="merged/platform/migrations"
mapfile -t migrations < <(find "$migration_dir" -maxdepth 1 -type f -name '[0-9][0-9][0-9]_*.sql' -print | sort)
if (("${#migrations[@]}" == 0)); then
  echo "No numbered PostgreSQL migrations found in $migration_dir" >&2
  exit 1
fi

expected=1
for migration in "${migrations[@]}"; do
  filename="${migration##*/}"
  prefix="${filename%%_*}"
  if [[ ! "$prefix" =~ ^[0-9]{3}$ ]] || ((10#$prefix != expected)); then
    printf 'Migration sequence gap: expected %03d, found %s\n' "$expected" "$filename" >&2
    exit 1
  fi
  printf 'Applying migration %s\n' "$filename"
  psql "$OMNIS_TEST_DATABASE_URL" -X -v ON_ERROR_STOP=1 -f "$migration"
  ((expected += 1))
done

# Check high-risk objects added by the latest queue and CodeEvolve migrations.
psql "$OMNIS_TEST_DATABASE_URL" -X -v ON_ERROR_STOP=1 <<'SQL'
DO $$
DECLARE
  protected_tables INTEGER;
  idempotency_index_valid BOOLEAN;
BEGIN
  IF to_regclass('omnis.tenant_validation_dispatch_queue') IS NULL THEN
    RAISE EXCEPTION 'validation dispatch queue table is missing';
  END IF;
  IF to_regclass('omnis.tenant_code_analysis') IS NULL THEN
    RAISE EXCEPTION 'tenant code-analysis table is missing';
  END IF;
  IF to_regclass('omnis.tenant_validation_artifact_receipt') IS NULL THEN
    RAISE EXCEPTION 'durable validation artifact receipt table is missing';
  END IF;

  SELECT count(*)
    INTO protected_tables
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
   WHERE n.nspname = 'omnis'
     AND c.relname IN ('tenant_validation_dispatch_queue', 'tenant_code_analysis', 'tenant_validation_artifact_receipt')
     AND c.relrowsecurity
     AND c.relforcerowsecurity;
  IF protected_tables <> 3 THEN
    RAISE EXCEPTION 'expected forced row-level security on queue, analysis, and artifact receipt tables';
  END IF;

  SELECT i.indisvalid
    INTO idempotency_index_valid
    FROM pg_index i
    JOIN pg_class idx ON idx.oid = i.indexrelid
    JOIN pg_namespace n ON n.oid = idx.relnamespace
   WHERE n.nspname = 'omnis'
     AND idx.relname = 'evidence_idempotency_key_uq';
  IF idempotency_index_valid IS DISTINCT FROM TRUE THEN
    RAISE EXCEPTION 'concurrent evidence idempotency index is missing or invalid';
  END IF;

  -- Dedicated worker roles receive only the capabilities their adapters use.
  IF NOT has_table_privilege('omnis_validation_scheduler', 'omnis.tenant_validation_dispatch', 'SELECT')
     OR NOT has_table_privilege('omnis_validation_scheduler', 'omnis.tenant_validation_dispatch', 'INSERT')
     OR NOT has_table_privilege('omnis_validation_scheduler', 'omnis.tenant_validation_dispatch', 'UPDATE')
     OR NOT has_table_privilege('omnis_validation_scheduler', 'omnis.tenant_validation_dispatch_queue', 'INSERT')
     OR NOT has_column_privilege('omnis_validation_scheduler', 'omnis.tenant_validation_dispatch_queue', 'acked_at', 'UPDATE') THEN
    RAISE EXCEPTION 'scheduler runtime grants are incomplete';
  END IF;
  IF NOT has_table_privilege('omnis_validation_collector', 'omnis.tenant_validation_dispatch', 'SELECT')
     OR NOT has_column_privilege('omnis_validation_collector', 'omnis.tenant_validation_dispatch', 'state', 'UPDATE')
     OR has_table_privilege('omnis_validation_collector', 'omnis.tenant_validation_dispatch', 'INSERT') THEN
    RAISE EXCEPTION 'collector runtime grants are incomplete or excessive';
  END IF;
  IF NOT has_table_privilege('omnis_validation_queue_consumer', 'omnis.tenant_validation_dispatch_queue', 'SELECT')
     OR NOT has_column_privilege('omnis_validation_queue_consumer', 'omnis.tenant_validation_dispatch_queue', 'lease_token', 'UPDATE')
     OR has_table_privilege('omnis_validation_queue_consumer', 'omnis.tenant_validation_dispatch', 'UPDATE') THEN
    RAISE EXCEPTION 'queue-consumer runtime grants are incomplete or excessive';
  END IF;
  IF has_table_privilege('omnis_app', 'omnis.tenant_validation_dispatch', 'SELECT')
     OR has_table_privilege('omnis_app', 'omnis.tenant_validation_dispatch_queue', 'SELECT') THEN
    RAISE EXCEPTION 'tenant-facing API role must not access worker-control tables';
  END IF;

  IF NOT has_table_privilege('omnis_validation_scheduler', 'omnis.tenant_validation_nonce', 'SELECT')
     OR NOT has_table_privilege('omnis_validation_scheduler', 'omnis.tenant_validation_nonce', 'INSERT')
     OR NOT has_column_privilege('omnis_validation_scheduler', 'omnis.tenant_validation_nonce', 'consumed_at', 'UPDATE')
     OR NOT has_function_privilege('omnis_validation_scheduler', 'omnis.consume_tenant_validation_nonce(uuid,uuid,text,text)', 'EXECUTE') THEN
    RAISE EXCEPTION 'scheduler nonce runtime grants are incomplete';
  END IF;
  IF NOT has_table_privilege('omnis_validation_collector', 'omnis.tenant_engineering_validation', 'SELECT')
     OR NOT has_table_privilege('omnis_validation_collector', 'omnis.tenant_engineering_validation', 'INSERT')
     OR NOT has_table_privilege('omnis_validation_collector', 'omnis.audit_event', 'SELECT')
     OR NOT has_table_privilege('omnis_validation_collector', 'omnis.audit_event', 'INSERT')
     OR NOT has_sequence_privilege('omnis_validation_collector', 'omnis.audit_event_sequence_seq', 'USAGE') THEN
    RAISE EXCEPTION 'collector evidence/audit runtime grants are incomplete';
  END IF;
  IF has_table_privilege('omnis_app', 'omnis.tenant_validation_nonce', 'SELECT')
     OR has_table_privilege('omnis_app', 'omnis.tenant_engineering_validation', 'SELECT')
     OR has_table_privilege('omnis_app', 'omnis.tenant_engineering_validation', 'INSERT') THEN
    RAISE EXCEPTION 'tenant-facing API role must not access nonce or validation evidence tables';
  END IF;


  -- Artifact receipts are written only through the scheduler capability.
  IF NOT has_function_privilege(
       'omnis_validation_scheduler',
       'omnis.record_validation_scheduler_artifact_receipts(uuid,uuid,uuid,jsonb)',
       'EXECUTE'
     ) THEN
    RAISE EXCEPTION 'scheduler role is missing durable artifact receipt capability';
  END IF;
  IF has_table_privilege(
       'omnis_validation_scheduler',
       'omnis.tenant_validation_artifact_receipt',
       'SELECT'
     ) OR has_table_privilege(
       'omnis_validation_scheduler',
       'omnis.tenant_validation_artifact_receipt',
       'INSERT'
     ) OR has_table_privilege(
       'omnis_app',
       'omnis.tenant_validation_artifact_receipt',
       'SELECT'
     ) THEN
    RAISE EXCEPTION 'artifact receipt table must not be directly accessible to runtime roles';
  END IF;
  IF EXISTS (
       SELECT 1 FROM pg_proc p
       JOIN pg_namespace n ON n.oid = p.pronamespace
       JOIN pg_roles r ON r.oid = p.proowner
       WHERE n.nspname = 'omnis'
         AND p.proname = 'record_validation_scheduler_artifact_receipts'
         AND (NOT r.rolbypassrls OR r.rolname = 'omnis_validation_scheduler')
     ) THEN
    RAISE EXCEPTION 'artifact receipt function must be owned by a privileged migration role';
  END IF;

  -- Artifact-transfer authorization is a boolean-only capability. The runtime
  -- role must be non-owner/non-BYPASSRLS and must not read the dispatch ledger.
  IF EXISTS (
       SELECT 1 FROM pg_roles
       WHERE rolname = 'omnis_validation_artifact_service'
         AND (rolsuper OR rolbypassrls)
     ) THEN
    RAISE EXCEPTION 'artifact service role must not be superuser or BYPASSRLS';
  END IF;
  IF NOT has_function_privilege(
       'omnis_validation_artifact_service',
       'omnis.authorize_validation_artifact_transfer(uuid,text)',
       'EXECUTE'
     ) THEN
    RAISE EXCEPTION 'artifact service role is missing execute on the attempt authorizer';
  END IF;
  IF NOT has_function_privilege(
       'omnis_validation_artifact_service',
       'omnis.authorize_validation_artifact_receipt(uuid,text,text,text,bigint)',
       'EXECUTE'
     ) THEN
    RAISE EXCEPTION 'artifact service role is missing execute on durable receipt verifier';
  END IF;
  IF has_table_privilege(
       'omnis_validation_artifact_service',
       'omnis.tenant_validation_artifact_receipt',
       'SELECT'
     ) OR has_table_privilege(
       'omnis_validation_artifact_service',
       'omnis.tenant_validation_artifact_receipt',
       'INSERT'
     ) OR has_table_privilege(
       'omnis_validation_artifact_service',
       'omnis.tenant_validation_artifact_receipt',
       'UPDATE'
     ) THEN
    RAISE EXCEPTION 'artifact service must use receipt capability without direct table access';
  END IF;
  IF EXISTS (
       SELECT 1 FROM pg_proc p
       JOIN pg_namespace n ON n.oid = p.pronamespace
       JOIN pg_roles r ON r.oid = p.proowner
       WHERE n.nspname = 'omnis'
         AND p.proname = 'authorize_validation_artifact_receipt'
         AND (NOT r.rolbypassrls OR r.rolname = 'omnis_validation_artifact_service')
     ) THEN
    RAISE EXCEPTION 'artifact receipt verifier must be owned by a privileged migration role';
  END IF;
  IF NOT has_function_privilege(
       'omnis_validation_artifact_service',
       'omnis.consume_validation_scheduler_artifact_upload(uuid,uuid,text,text,timestamp with time zone)',
       'EXECUTE'
     ) THEN
    RAISE EXCEPTION 'artifact service role is missing execute on the scheduler upload gate';
  END IF;
  IF has_table_privilege(
       'omnis_validation_artifact_service',
       'omnis.validation_scheduler_artifact_upload_slot',
       'SELECT'
     )
     OR has_table_privilege(
       'omnis_validation_artifact_service',
       'omnis.validation_scheduler_artifact_upload_slot',
       'INSERT'
     )
     OR has_table_privilege(
       'omnis_validation_artifact_service',
       'omnis.validation_scheduler_artifact_upload_slot',
       'UPDATE'
     ) THEN
    RAISE EXCEPTION 'artifact service role must not access upload replay slots directly';
  END IF;
  IF EXISTS (
       SELECT 1
       FROM pg_proc p
       JOIN pg_namespace n ON n.oid = p.pronamespace
       CROSS JOIN LATERAL aclexplode(
         coalesce(p.proacl, acldefault('f', p.proowner))
       ) acl
       WHERE n.nspname = 'omnis'
         AND p.proname = 'authorize_validation_artifact_transfer'
         AND acl.grantee = 0
         AND acl.privilege_type = 'EXECUTE'
     ) THEN
    RAISE EXCEPTION 'artifact authorizer must not be executable by PUBLIC';
  END IF;
  IF has_table_privilege(
       'omnis_validation_artifact_service',
       'omnis.tenant_validation_dispatch',
       'SELECT'
     )
     OR has_table_privilege(
       'omnis_validation_artifact_service',
       'omnis.tenant_validation_dispatch',
       'INSERT'
     )
     OR has_table_privilege(
       'omnis_validation_artifact_service',
       'omnis.tenant_validation_dispatch',
       'UPDATE'
     ) THEN
    RAISE EXCEPTION 'artifact service role must not have direct dispatch-ledger access';
  END IF;

  -- SECURITY DEFINER ownership must remain with the privileged migration
  -- owner, never the restricted artifact runtime role.
  IF NOT EXISTS (
       SELECT 1
       FROM pg_proc p
       JOIN pg_namespace n ON n.oid = p.pronamespace
       JOIN pg_roles owner_role ON owner_role.oid = p.proowner
       WHERE n.nspname = 'omnis'
         AND p.proname = 'authorize_validation_artifact_transfer'
         AND owner_role.rolbypassrls
         AND owner_role.rolname <> 'omnis_validation_artifact_service'
     ) THEN
    RAISE EXCEPTION 'artifact authorizer must be owned by a BYPASSRLS migration role';
  END IF;

  IF NOT has_function_privilege(
       'omnis_validation_worker_claim',
       'omnis.claim_validation_dispatch_by_attempt(uuid,text)',
       'EXECUTE'
     ) OR NOT has_function_privilege(
       'omnis_validation_worker_claim',
       'omnis.consume_validation_worker_credential(uuid,timestamp with time zone)',
       'EXECUTE'
     ) THEN
    RAISE EXCEPTION 'CircleCI worker claim role is missing a required narrow function capability';
  END IF;
  IF has_table_privilege(
       'omnis_validation_worker_claim',
       'omnis.tenant_validation_dispatch',
       'SELECT'
     ) OR has_table_privilege(
       'omnis_validation_worker_claim',
       'omnis.tenant_validation_dispatch',
       'UPDATE'
     ) OR has_table_privilege(
       'omnis_validation_worker_claim',
       'omnis.tenant_validation_dispatch_queue',
       'SELECT'
     ) THEN
    RAISE EXCEPTION 'CircleCI worker claim role must not have direct worker-control table access';
  END IF;
  IF EXISTS (
       SELECT 1 FROM pg_roles
       WHERE rolname = 'omnis_validation_worker_claim'
         AND (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolbypassrls)
     ) THEN
    RAISE EXCEPTION 'CircleCI worker claim capability role must be NOLOGIN, non-owner, and non-BYPASSRLS';
  END IF;
  IF NOT EXISTS (
       SELECT 1
       FROM pg_proc p
       JOIN pg_namespace n ON n.oid = p.pronamespace
       JOIN pg_roles owner_role ON owner_role.oid = p.proowner
       WHERE n.nspname = 'omnis'
         AND p.proname = 'claim_validation_dispatch_by_attempt'
         AND owner_role.rolbypassrls
         AND owner_role.rolname <> 'omnis_validation_worker_claim'
     ) THEN
    RAISE EXCEPTION 'CircleCI claim function must be owned by a privileged migration role';
  END IF;
END
$$;
SQL


# Exercise the actual SECURITY DEFINER capability as the restricted runtime role.
# The same attempt UUID is deliberately inserted in two tenants to prove the
# function fails closed on cross-tenant ambiguity.
psql "$OMNIS_TEST_DATABASE_URL" -X -v ON_ERROR_STOP=1 <<'SQL'
SELECT gen_random_uuid() AS tenant_id \gset
SELECT gen_random_uuid() AS principal_id \gset
SELECT gen_random_uuid() AS job_id \gset
SELECT gen_random_uuid() AS attempt_id \gset
SELECT gen_random_uuid() AS published_attempt_id \gset
SELECT gen_random_uuid() AS terminal_attempt_id \gset
INSERT INTO omnis.tenant (tenant_id, slug, display_name)
VALUES (:'tenant_id', 'artifact-ci-' || left(:'tenant_id', 12), 'Artifact CI tenant');
INSERT INTO omnis.principal (principal_id, email, display_name)
VALUES (:'principal_id', 'artifact-ci-' || left(:'principal_id', 12) || '@example.test', 'Artifact CI principal');
INSERT INTO omnis.tenant_engineering_job
  (job_id, tenant_id, proposal, proposal_sha256, created_by)
VALUES (:'job_id', :'tenant_id', '{"kind":"artifact-authorizer-ci"}'::jsonb,
        repeat('a', 64), :'principal_id');
INSERT INTO omnis.tenant_validation_dispatch
  (tenant_id, job_id, attempt_id, worker_id, manifest_sha256,
   signed_manifest, state, publishing_at, published_at, started_at)
VALUES (:'tenant_id', :'job_id', :'attempt_id', 'worker-ci',
        repeat('b', 64), '{"ci":true}'::jsonb, 'running',
        now(), now(), now());
INSERT INTO omnis.tenant_validation_dispatch
  (tenant_id, job_id, attempt_id, worker_id, manifest_sha256,
   signed_manifest, state, publishing_at, published_at)
VALUES (:'tenant_id', :'job_id', :'published_attempt_id', 'worker-ci',
        repeat('e', 64), '{"ci":true}'::jsonb, 'published', now(), now());
INSERT INTO omnis.tenant_validation_dispatch
  (tenant_id, job_id, attempt_id, worker_id, manifest_sha256,
   signed_manifest, state, publishing_at, published_at, started_at, completed_at)
VALUES (:'tenant_id', :'job_id', :'terminal_attempt_id', 'worker-ci',
        repeat('f', 64), '{"ci":true}'::jsonb, 'failed', now(), now(), now(), now());

SET ROLE omnis_validation_artifact_service;
SELECT omnis.authorize_validation_artifact_transfer(:'attempt_id', 'worker-ci') AS active_match \gset
\if :active_match
  \echo 'PASS: assigned worker authorized for active attempt'
\else
  \echo 'FAIL: assigned worker denied for active attempt'
  \quit 1
\endif
SELECT omnis.authorize_validation_artifact_transfer(:'attempt_id', 'other-worker') AS wrong_worker_match \gset
\if :wrong_worker_match
  \echo 'FAIL: mismatched worker was authorized'
  \quit 1
\else
  \echo 'PASS: mismatched worker denied'
\endif
SELECT omnis.authorize_validation_artifact_transfer(:'published_attempt_id', 'worker-ci') AS published_match \gset
\if :published_match
  \echo 'PASS: assigned worker authorized for published attempt'
\else
  \echo 'FAIL: published attempt was denied'
  \quit 1
\endif
SELECT omnis.authorize_validation_artifact_transfer(:'terminal_attempt_id', 'worker-ci') AS terminal_match \gset
\if :terminal_match
  \echo 'FAIL: terminal attempt was authorized'
  \quit 1
\else
  \echo 'PASS: terminal attempt denied'
\endif
RESET ROLE;

-- A second tenant may legally reuse the tenant-scoped attempt UUID. The
-- boolean authorizer must reject this ambiguous identity instead of choosing.
SELECT gen_random_uuid() AS tenant2_id \gset
SELECT gen_random_uuid() AS principal2_id \gset
SELECT gen_random_uuid() AS job2_id \gset
INSERT INTO omnis.tenant (tenant_id, slug, display_name)
VALUES (:'tenant2_id', 'artifact-ci-' || left(:'tenant2_id', 12), 'Artifact CI tenant two');
INSERT INTO omnis.principal (principal_id, email, display_name)
VALUES (:'principal2_id', 'artifact-ci-' || left(:'principal2_id', 12) || '@example.test', 'Artifact CI principal two');
INSERT INTO omnis.tenant_engineering_job
  (job_id, tenant_id, proposal, proposal_sha256, created_by)
VALUES (:'job2_id', :'tenant2_id', '{"kind":"artifact-authorizer-ci"}'::jsonb,
        repeat('c', 64), :'principal2_id');
INSERT INTO omnis.tenant_validation_dispatch
  (tenant_id, job_id, attempt_id, worker_id, manifest_sha256,
   signed_manifest, state, publishing_at, published_at, started_at)
VALUES (:'tenant2_id', :'job2_id', :'attempt_id', 'worker-ci',
        repeat('d', 64), '{"ci":true}'::jsonb, 'running',
        now(), now(), now());

SET ROLE omnis_validation_artifact_service;
SELECT omnis.authorize_validation_artifact_transfer(:'attempt_id', 'worker-ci') AS ambiguous_match \gset
\if :ambiguous_match
  \echo 'FAIL: cross-tenant ambiguous attempt was authorized'
  \quit 1
\else
  \echo 'PASS: cross-tenant ambiguous attempt denied'
\endif
RESET ROLE;


SQL

# Exercise the scheduler-only prepared-attempt upload gate as the restricted role.
psql "$OMNIS_TEST_DATABASE_URL" -X -v ON_ERROR_STOP=1 -f scripts/ci/test_scheduler_artifact_upload_gate.sql
psql "$OMNIS_TEST_DATABASE_URL" -X -v ON_ERROR_STOP=1 -f scripts/ci/test_validation_artifact_receipts.sql
psql "$OMNIS_TEST_DATABASE_URL" -X -v ON_ERROR_STOP=1 -f scripts/ci/test_circleci_worker_claim_gate.sql
psql "$OMNIS_TEST_DATABASE_URL" -X -v ON_ERROR_STOP=1 -f scripts/ci/test_circleci_exchange_scope_gate.sql

printf 'Validated %d PostgreSQL migrations and critical schema invariants.\n' "${#migrations[@]}"
