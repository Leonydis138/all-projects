-- Verify the scheduler-only durable receipt capability end to end.
SELECT gen_random_uuid() AS tenant_id \gset
SELECT gen_random_uuid() AS principal_id \gset
SELECT gen_random_uuid() AS job_id \gset
SELECT gen_random_uuid() AS attempt_id \gset
INSERT INTO omnis.tenant (tenant_id, slug, display_name)
VALUES (:'tenant_id', 'artifact-receipts-' || left(:'tenant_id', 12), 'Artifact receipt CI tenant');
INSERT INTO omnis.principal (principal_id, email, display_name)
VALUES (:'principal_id', 'artifact-receipts-' || left(:'principal_id', 12) || '@example.test', 'Artifact receipt CI principal');
INSERT INTO omnis.tenant_membership (tenant_id, principal_id, role, status)
VALUES (:'tenant_id', :'principal_id', 'operator', 'active');
INSERT INTO omnis.tenant_engineering_job
  (job_id, tenant_id, proposal, proposal_sha256, created_by)
VALUES (:'job_id', :'tenant_id', '{"kind":"artifact-receipt-ci"}'::jsonb,
        repeat('a', 64), :'principal_id');
INSERT INTO omnis.tenant_validation_dispatch
  (tenant_id, job_id, attempt_id, worker_id, manifest_sha256, signed_manifest, state)
VALUES (:'tenant_id', :'job_id', :'attempt_id', 'worker-receipt-ci',
        repeat('b', 64), '{"ci":true}'::jsonb, 'prepared');

SET ROLE omnis_validation_scheduler;
SELECT set_config('omnis.tenant_id', :'tenant_id', false);
SELECT set_config('omnis.principal_id', :'principal_id', false);
SELECT omnis.record_validation_scheduler_artifact_receipts(
  :'tenant_id', :'principal_id', :'attempt_id',
  jsonb_build_array(
    jsonb_build_object('attempt_id', :'attempt_id', 'artifact_name', 'snapshot.tar', 'sha256', repeat('c', 64), 'size_bytes', 1024),
    jsonb_build_object('attempt_id', :'attempt_id', 'artifact_name', 'patch.diff', 'sha256', repeat('d', 64), 'size_bytes', 128)
  )
) AS recorded \gset
\if :recorded
  \echo 'PASS: exact two artifact receipts recorded through scheduler capability'
\else
  \echo 'FAIL: artifact receipt capability returned false'
  \quit 1
\endif
RESET ROLE;

-- Receipt evidence must exist before the dispatch can enter the worker-visible state.
UPDATE omnis.tenant_validation_dispatch
   SET state = 'publishing', publishing_at = now()
 WHERE tenant_id = :'tenant_id' AND attempt_id = :'attempt_id';
UPDATE omnis.tenant_validation_dispatch
   SET state = 'published', published_at = now(), broker_message_id = 'artifact-receipt-ci'
 WHERE tenant_id = :'tenant_id' AND attempt_id = :'attempt_id';
UPDATE omnis.tenant_validation_dispatch
   SET state = 'running', started_at = now()
 WHERE tenant_id = :'tenant_id' AND attempt_id = :'attempt_id';

SET ROLE omnis_validation_artifact_service;
SELECT omnis.authorize_validation_artifact_receipt(
  :'attempt_id', 'worker-receipt-ci', 'snapshot.tar', repeat('c', 64), 1024
) AS receipt_match \gset
\if :receipt_match
  \echo 'PASS: worker download matched its durable artifact receipt'
\else
  \echo 'FAIL: exact artifact receipt was not authorized'
  \quit 1
\endif
SELECT omnis.authorize_validation_artifact_receipt(
  :'attempt_id', 'worker-receipt-ci', 'snapshot.tar', repeat('e', 64), 1024
) AS wrong_digest \gset
\if :wrong_digest
  \echo 'FAIL: mismatched artifact digest was authorized'
  \quit 1
\else
  \echo 'PASS: mismatched artifact digest denied'
\endif
RESET ROLE;


SELECT count(*) = 2 AS exact_receipts
  FROM omnis.tenant_validation_artifact_receipt
 WHERE tenant_id = :'tenant_id' AND attempt_id = :'attempt_id' \gset
\if :exact_receipts
  \echo 'PASS: both receipts are durably visible to the migration verifier'
\else
  \echo 'FAIL: expected exactly two durable receipt rows'
  \quit 1
\endif

SELECT set_config('omnis.test_attempt_id', :'attempt_id', false);
DO $receipt_test$
DECLARE mutation_blocked BOOLEAN := FALSE;
BEGIN
  BEGIN
    UPDATE omnis.tenant_validation_artifact_receipt
       SET size_bytes = size_bytes + 1
     WHERE attempt_id = current_setting('omnis.test_attempt_id')::uuid;
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'validation artifact receipts are append-only' THEN
      mutation_blocked := TRUE;
    ELSE
      RAISE;
    END IF;
  END;
  IF NOT mutation_blocked THEN
    RAISE EXCEPTION 'append-only receipt trigger allowed an update';
  END IF;
END;
$receipt_test$;

-- The scheduler and API roles cannot read or write the private receipt table.
DO $$
BEGIN
  IF has_table_privilege('omnis_validation_scheduler', 'omnis.tenant_validation_artifact_receipt', 'SELECT')
     OR has_table_privilege('omnis_validation_scheduler', 'omnis.tenant_validation_artifact_receipt', 'INSERT')
     OR has_table_privilege('omnis_app', 'omnis.tenant_validation_artifact_receipt', 'SELECT') THEN
    RAISE EXCEPTION 'runtime role has direct artifact receipt table access';
  END IF;
END;
$$;
