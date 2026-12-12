-- Verify the dynamic CircleCI exchange scope and its function-only database role.
\set ON_ERROR_STOP on

DO $role_audit$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles
         WHERE rolname = 'omnis_validation_circleci_exchange'
           AND NOT rolcanlogin AND NOT rolsuper AND NOT rolcreatedb
           AND NOT rolcreaterole AND NOT rolreplication AND NOT rolbypassrls
    ) THEN
        RAISE EXCEPTION 'CircleCI exchange capability role has unsafe attributes';
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_roles
         WHERE rolname = 'omnis_validation_circleci_exchange_login'
           AND rolcanlogin AND NOT rolsuper AND NOT rolcreatedb
           AND NOT rolcreaterole AND NOT rolreplication AND NOT rolbypassrls
    ) THEN
        RAISE EXCEPTION 'CircleCI exchange LOGIN role has unsafe attributes';
    END IF;

    IF NOT pg_has_role(
        'omnis_validation_circleci_exchange_login',
        'omnis_validation_circleci_exchange',
        'MEMBER'
    ) THEN
        RAISE EXCEPTION 'CircleCI exchange LOGIN does not inherit its capability role';
    END IF;

    IF has_table_privilege(
        'omnis_validation_circleci_exchange_login',
        'omnis.tenant_circleci_pipeline_dispatch',
        'SELECT'
    ) OR has_table_privilege(
        'omnis_validation_circleci_exchange_login',
        'omnis.tenant_validation_dispatch',
        'SELECT'
    ) OR has_table_privilege(
        'omnis_validation_circleci_exchange_login',
        'omnis.tenant_membership',
        'SELECT'
    ) THEN
        RAISE EXCEPTION 'CircleCI exchange LOGIN has direct tenant-table access';
    END IF;

    IF NOT has_function_privilege(
        'omnis_validation_circleci_exchange_login',
        'omnis.resolve_circleci_exchange_scope(uuid,uuid,text,uuid,text)',
        'EXECUTE'
    ) OR NOT has_function_privilege(
        'omnis_validation_circleci_exchange_login',
        'omnis.get_circleci_attempt_authorization_record(uuid,uuid,uuid,uuid,text,uuid,text)',
        'EXECUTE'
    ) THEN
        RAISE EXCEPTION 'CircleCI exchange LOGIN is missing a required narrow function capability';
    END IF;

    IF has_function_privilege(
        'omnis_validation_circleci_exchange_login',
        'omnis.authenticate_api_credential(text,uuid,text)',
        'EXECUTE'
    ) OR has_function_privilege(
        'omnis_validation_circleci_exchange_login',
        'omnis.claim_validation_dispatch_by_attempt(uuid,text)',
        'EXECUTE'
    ) THEN
        RAISE EXCEPTION 'CircleCI exchange LOGIN inherited an unrelated security capability';
    END IF;

    IF NOT EXISTS (
        SELECT 1
          FROM pg_proc AS function
          JOIN pg_namespace AS namespace ON namespace.oid = function.pronamespace
          JOIN pg_roles AS owner_role ON owner_role.oid = function.proowner
         WHERE namespace.nspname = 'omnis'
           AND function.proname = 'resolve_circleci_exchange_scope'
           AND owner_role.rolbypassrls
           AND owner_role.rolname <> 'omnis_validation_circleci_exchange_login'
    ) THEN
        RAISE EXCEPTION 'CircleCI scope resolver must be owned by a privileged migration role';
    END IF;

    IF NOT EXISTS (
        SELECT 1
          FROM pg_index AS index_record
          JOIN pg_class AS index_class ON index_class.oid = index_record.indexrelid
          JOIN pg_namespace AS namespace ON namespace.oid = index_class.relnamespace
         WHERE namespace.nspname = 'omnis'
           AND index_class.relname = 'tenant_circleci_pipeline_dispatch_attempt_uidx'
           AND index_record.indisunique
           AND index_record.indisvalid
    ) THEN
        RAISE EXCEPTION 'CircleCI dispatch attempt UUID must be globally unique';
    END IF;
END;
$role_audit$;

SELECT gen_random_uuid() AS tenant_id \gset
SELECT gen_random_uuid() AS principal_id \gset
SELECT gen_random_uuid() AS job_id \gset
SELECT gen_random_uuid() AS attempt_id \gset
SELECT gen_random_uuid() AS project_id \gset
SELECT gen_random_uuid() AS pipeline_definition_id \gset
SELECT gen_random_uuid() AS pipeline_id \gset
SELECT gen_random_uuid() AS wrong_project_id \gset

INSERT INTO omnis.tenant (tenant_id, slug, display_name)
VALUES (:'tenant_id', 'circleci-scope-' || left(:'tenant_id', 12), 'CircleCI scope test tenant');
INSERT INTO omnis.principal (principal_id, email, display_name)
VALUES (:'principal_id', 'circleci-scope-' || left(:'principal_id', 12) || '@example.test', 'CircleCI scope test principal');
INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status)
VALUES (:'tenant_id', :'principal_id', 'operator', 'active');
INSERT INTO omnis.tenant_engineering_job
    (job_id, tenant_id, proposal, proposal_sha256, created_by)
VALUES (:'job_id', :'tenant_id', '{"kind":"circleci-exchange-scope-ci"}'::jsonb,
        repeat('a', 64), :'principal_id');

INSERT INTO omnis.tenant_validation_dispatch
    (tenant_id, job_id, attempt_id, worker_id, manifest_sha256,
     signed_manifest, state, publishing_at, published_at)
VALUES (
    :'tenant_id', :'job_id', :'attempt_id', 'circleci-scope-worker',
    repeat('b', 64), '{"ci":true}'::jsonb, 'published', now(), now()
);

INSERT INTO omnis.tenant_circleci_pipeline_dispatch
    (tenant_id, principal_id, attempt_id, circleci_project_id,
     circleci_project_slug, pipeline_definition_id, checkout_source,
     checkout_ref, config_source, config_ref, snapshot_sha256,
     patch_sha256, request_fingerprint, state, circleci_pipeline_id,
     triggering_at, triggered_at)
VALUES (
    :'tenant_id', :'principal_id', :'attempt_id', :'project_id',
    'gh/Leonydis138/all-projects', :'pipeline_definition_id',
    'github.com/Leonydis138/all-projects', 'refs/heads/main',
    'github.com/Leonydis138/all-projects', 'refs/heads/main',
    repeat('c', 64), repeat('d', 64), repeat('e', 64),
    'triggered', :'pipeline_id', now(), now()
);

SET ROLE omnis_validation_circleci_exchange_login;

SELECT count(*) = 1 AS exact_scope
  FROM omnis.resolve_circleci_exchange_scope(
      :'attempt_id', :'project_id', 'gh/Leonydis138/all-projects',
      :'pipeline_definition_id', 'circleci-scope-worker'
  ) \gset
\if :exact_scope
  \echo 'PASS: verified attempt resolved to its persisted tenant and principal'
\else
  \echo 'FAIL: exact CircleCI attempt scope was not resolved'
  \quit 1
\endif

SELECT count(*) = 0 AS wrong_project_denied
  FROM omnis.resolve_circleci_exchange_scope(
      :'attempt_id', :'wrong_project_id', 'gh/Leonydis138/all-projects',
      :'pipeline_definition_id', 'circleci-scope-worker'
  ) \gset
\if :wrong_project_denied
  \echo 'PASS: mismatched CircleCI project was denied'
\else
  \echo 'FAIL: mismatched CircleCI project was authorized'
  \quit 1
\endif

SELECT count(*) = 0 AS wrong_worker_denied
  FROM omnis.resolve_circleci_exchange_scope(
      :'attempt_id', :'project_id', 'gh/Leonydis138/all-projects',
      :'pipeline_definition_id', 'other-worker'
  ) \gset
\if :wrong_worker_denied
  \echo 'PASS: mismatched worker identity was denied'
\else
  \echo 'FAIL: mismatched worker identity was authorized'
  \quit 1
\endif

SELECT count(*) = 1 AS exact_authorization_record
  FROM omnis.get_circleci_attempt_authorization_record(
      :'tenant_id', :'principal_id', :'attempt_id', :'project_id',
      'gh/Leonydis138/all-projects', :'pipeline_definition_id',
      'circleci-scope-worker'
  ) \gset
\if :exact_authorization_record
  \echo 'PASS: exchange service read the exact persisted authorization record'
\else
  \echo 'FAIL: exact persisted authorization record was unavailable'
  \quit 1
\endif

DO $direct_access$
BEGIN
    BEGIN
        PERFORM 1 FROM omnis.tenant_circleci_pipeline_dispatch;
        RAISE EXCEPTION 'CircleCI exchange LOGIN unexpectedly read the dispatch table';
    EXCEPTION
        WHEN insufficient_privilege THEN
            RAISE NOTICE 'PASS: CircleCI exchange LOGIN cannot directly read dispatch rows';
    END;
END;
$direct_access$;

RESET ROLE;

UPDATE omnis.tenant_membership
   SET status = 'suspended'
 WHERE tenant_id = :'tenant_id'
   AND principal_id = :'principal_id';

SET ROLE omnis_validation_circleci_exchange_login;
SELECT count(*) = 0 AS suspended_membership_denied
  FROM omnis.resolve_circleci_exchange_scope(
      :'attempt_id', :'project_id', 'gh/Leonydis138/all-projects',
      :'pipeline_definition_id', 'circleci-scope-worker'
  ) \gset
\if :suspended_membership_denied
  \echo 'PASS: suspended tenant membership invalidated exchange scope'
\else
  \echo 'FAIL: suspended tenant membership retained exchange scope'
  \quit 1
\endif
RESET ROLE;
