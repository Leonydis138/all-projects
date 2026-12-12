\set ON_ERROR_STOP on
SELECT gen_random_uuid() AS tenant_id \gset
SELECT gen_random_uuid() AS principal_id \gset
SELECT gen_random_uuid() AS job_id \gset
SELECT gen_random_uuid() AS attempt_id \gset

INSERT INTO omnis.tenant (tenant_id, slug, display_name)
VALUES (:'tenant_id', 'circleci-claim-' || left(:'tenant_id', 12), 'CircleCI claim test tenant');
INSERT INTO omnis.principal (principal_id, email, display_name)
VALUES (:'principal_id', 'circleci-claim-' || left(:'principal_id', 12) || '@example.test', 'CircleCI claim test principal');
INSERT INTO omnis.tenant_engineering_job
  (job_id, tenant_id, proposal, proposal_sha256, created_by)
VALUES (:'job_id', :'tenant_id', '{"kind":"circleci-claim-gate-ci"}'::jsonb,
        repeat('a', 64), :'principal_id');

INSERT INTO omnis.tenant_validation_dispatch
  (tenant_id, job_id, attempt_id, worker_id, manifest_sha256,
   signed_manifest, state, publishing_at, published_at)
VALUES (
  :'tenant_id', :'job_id', :'attempt_id', 'circleci-claim-ci',
  repeat('b', 64),
  jsonb_build_object(
    'key_id', 'ci-key',
    'signature', 'ci-signature',
    'payload', jsonb_build_object(
      'tenant_id', :'tenant_id',
      'job_id', :'job_id',
      'attempt_id', :'attempt_id',
      'audience', 'circleci-claim-ci'
    )
  ),
  'published', clock_timestamp(), clock_timestamp()
);

SET ROLE omnis_validation_worker_claim;
SELECT count(*) = 1 AS first_claim
  FROM omnis.claim_validation_dispatch_by_attempt(:'attempt_id', 'circleci-claim-ci') \gset
\if :first_claim
  \echo 'PASS: assigned worker claimed exactly one published attempt'
\else
  \echo 'FAIL: assigned worker could not claim published attempt'
  \quit 1
\endif

SELECT count(*) = 0 AS replay_rejected
  FROM omnis.claim_validation_dispatch_by_attempt(:'attempt_id', 'circleci-claim-ci') \gset
\if :replay_rejected
  \echo 'PASS: repeated claim was rejected'
\else
  \echo 'FAIL: repeated claim returned a dispatch'
  \quit 1
\endif

SELECT count(*) = 0 AS wrong_worker_rejected
  FROM omnis.claim_validation_dispatch_by_attempt(:'attempt_id', 'other-worker') \gset
\if :wrong_worker_rejected
  \echo 'PASS: mismatched worker identity was rejected'
\else
  \echo 'FAIL: mismatched worker identity returned a dispatch'
  \quit 1
\endif
RESET ROLE;
