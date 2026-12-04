-- Exercise the SECURITY DEFINER prepared-attempt upload gate as the restricted role.
SELECT gen_random_uuid() AS tenant_id \gset
SELECT gen_random_uuid() AS principal_id \gset
SELECT gen_random_uuid() AS job_id \gset
SELECT gen_random_uuid() AS attempt_id \gset
SELECT gen_random_uuid() AS failed_attempt_id \gset
SELECT gen_random_uuid() AS token_id \gset
INSERT INTO omnis.tenant (tenant_id, slug, display_name)
VALUES (:'tenant_id', 'scheduler-upload-' || left(:'tenant_id', 12), 'Scheduler upload CI tenant');
INSERT INTO omnis.principal (principal_id, email, display_name)
VALUES (:'principal_id', 'scheduler-upload-' || left(:'principal_id', 12) || '@example.test', 'Scheduler upload CI principal');
INSERT INTO omnis.tenant_engineering_job
  (job_id, tenant_id, proposal, proposal_sha256, created_by)
VALUES (:'job_id', :'tenant_id', '{"kind":"scheduler-upload-gate-ci"}'::jsonb,
        repeat('a', 64), :'principal_id');
INSERT INTO omnis.tenant_validation_dispatch
  (tenant_id, job_id, attempt_id, worker_id, manifest_sha256, signed_manifest, state)
VALUES
  (:'tenant_id', :'job_id', :'attempt_id', 'worker-upload-ci',
   repeat('b', 64), '{"ci":true}'::jsonb, 'prepared'),
  (:'tenant_id', :'job_id', :'failed_attempt_id', 'worker-upload-ci',
   repeat('c', 64), '{"ci":true}'::jsonb, 'failed');

SET ROLE omnis_validation_artifact_service;
SELECT omnis.consume_validation_scheduler_artifact_upload(
  :'token_id', :'attempt_id', 'worker-upload-ci', 'snapshot.tar', now() + interval '2 minutes'
) AS first_snapshot \gset
\if :first_snapshot
  \echo 'PASS: first prepared snapshot slot consumed'
\else
  \echo 'FAIL: first prepared snapshot slot denied'
  \quit 1
\endif

SELECT omnis.consume_validation_scheduler_artifact_upload(
  :'token_id', :'attempt_id', 'worker-upload-ci', 'snapshot.tar', now() + interval '2 minutes'
) AS replay_snapshot \gset
\if :replay_snapshot
  \echo 'FAIL: snapshot upload replay accepted'
  \quit 1
\else
  \echo 'PASS: snapshot upload replay denied'
\endif

SELECT omnis.consume_validation_scheduler_artifact_upload(
  :'token_id', :'attempt_id', 'worker-upload-ci', 'patch.diff', now() + interval '2 minutes'
) AS first_patch \gset
\if :first_patch
  \echo 'PASS: same credential may consume the distinct patch slot'
\else
  \echo 'FAIL: distinct patch slot denied'
  \quit 1
\endif

SELECT omnis.consume_validation_scheduler_artifact_upload(
  gen_random_uuid(), :'attempt_id', 'other-worker', 'patch.diff', now() + interval '2 minutes'
) AS wrong_worker \gset
\if :wrong_worker
  \echo 'FAIL: wrong worker was authorized'
  \quit 1
\else
  \echo 'PASS: wrong worker denied'
\endif

SELECT omnis.consume_validation_scheduler_artifact_upload(
  gen_random_uuid(), :'failed_attempt_id', 'worker-upload-ci', 'snapshot.tar', now() + interval '2 minutes'
) AS terminal_attempt \gset
\if :terminal_attempt
  \echo 'FAIL: terminal attempt accepted scheduler upload'
  \quit 1
\else
  \echo 'PASS: terminal attempt denied'
\endif
RESET ROLE;

-- A tenant-scoped attempt UUID collision must fail closed globally.
SELECT gen_random_uuid() AS tenant2_id \gset
SELECT gen_random_uuid() AS principal2_id \gset
SELECT gen_random_uuid() AS job2_id \gset
INSERT INTO omnis.tenant (tenant_id, slug, display_name)
VALUES (:'tenant2_id', 'scheduler-upload-' || left(:'tenant2_id', 12), 'Scheduler upload CI tenant two');
INSERT INTO omnis.principal (principal_id, email, display_name)
VALUES (:'principal2_id', 'scheduler-upload-' || left(:'principal2_id', 12) || '@example.test', 'Scheduler upload CI principal two');
INSERT INTO omnis.tenant_engineering_job
  (job_id, tenant_id, proposal, proposal_sha256, created_by)
VALUES (:'job2_id', :'tenant2_id', '{"kind":"scheduler-upload-gate-ci"}'::jsonb,
        repeat('d', 64), :'principal2_id');
INSERT INTO omnis.tenant_validation_dispatch
  (tenant_id, job_id, attempt_id, worker_id, manifest_sha256, signed_manifest, state)
VALUES (:'tenant2_id', :'job2_id', :'attempt_id', 'worker-upload-ci',
        repeat('e', 64), '{"ci":true}'::jsonb, 'prepared');

SET ROLE omnis_validation_artifact_service;
SELECT omnis.consume_validation_scheduler_artifact_upload(
  gen_random_uuid(), :'attempt_id', 'worker-upload-ci', 'snapshot.tar', now() + interval '2 minutes'
) AS ambiguous_attempt \gset
\if :ambiguous_attempt
  \echo 'FAIL: cross-tenant ambiguous attempt was authorized'
  \quit 1
\else
  \echo 'PASS: cross-tenant ambiguous attempt denied'
\endif
RESET ROLE;
