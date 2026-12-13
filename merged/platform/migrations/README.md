# OMNIS PostgreSQL migrations

Apply migrations in numeric order using a database-owner or migration role before enabling PostgreSQL-backed OMNIS storage:

1. `001_evidence_and_audit.sql` creates the `omnis` schema and ledger tables.
2. `002_ledger_immutability.sql` hardens hash formats, removes default PUBLIC privileges, and blocks UPDATE, DELETE, and TRUNCATE.
3. `003_audit_event_canonical_payload.sql` adds the canonical audit-event body required by the PostgreSQL audit adapter.
4. `004_evidence_idempotency.sql` adds an optional unique client idempotency key and builds its unique index concurrently so normal evidence writes can continue.
5. `005_case_insensitive_source_uri.sql` atomically replaces the original case-sensitive HTTP(S) constraint; it installs the new check as NOT VALID and validates it without blocking ordinary writes.
6. `006_tenant_identity.sql` creates tenants, principals, memberships, and HMAC-digested API credentials.
7. `007_tenant_evidence.sql` creates a per-tenant append-only evidence ledger with forced row-level security, per-tenant idempotency, and tenant-local hash chains.
8. `008_identity_row_security.sql` enforces transaction-local tenant row security on tenant, membership, and API credential tables.
9. `009_tenant_bound_credentials.sql` binds every API credential to one tenant, safely backfills unambiguous legacy credentials, and updates the RLS policy.
10. `010_tenant_audit.sql` creates an independent append-only audit chain per tenant with forced RLS.
11. `011_tenant_decision_rules.sql` adds tenant-owned decision rules with forced RLS and principal attribution.
12. `012_tenant_assistant_conversations.sql` adds tenant-isolated assistant conversations and message history with forced RLS.
13. `013_tenant_usage_metering.sql` adds tenant usage events, rolling-minute counters, and configurable monthly request quotas with forced RLS.
14. `014_tenant_usage_policy_member_reads.sql` fixes quota-policy visibility so every active member can read the tenant's configured limit; policy ownership remains audit metadata, not a read restriction.
15. `015_tenant_audit_active_actor.sql` requires every tenant audit insert to be attributed to the transaction's authenticated principal, with active membership, principal, and tenant status.
16. `016_tenant_evidence_and_rules_active_actor.sql` binds tenant evidence submissions and decision-rule mutations to the transaction principal, requiring active membership, principal, and tenant status.
17. `017_tenant_lifecycle_storage_rls.sql` requires active tenant/principal/membership state for assistant and usage operations, makes message and usage-event history append-only, and separates credential read, issue, and revocation policies.
18. `018_tenant_engineering_jobs.sql` adds tenant-isolated engineering proposals and one-way, human-attributed approval/rejection decisions.
19. `019_tenant_engineering_validation_evidence.sql` adds append-only validation evidence bound to the exact proposal and patch digests, with database-side report hashing and forced RLS.
20. `020_engineering_validation_parent_lock.sql` serializes validation-evidence insertion against the proposal's approval/rejection transition so the proposed-state check remains valid through commit.
21. `021_tenant_validation_nonce_registry.sql` stores only nonce digests and provides an atomic, tenant-scoped, one-time consume operation for signed validation manifests.
22. `022_verified_validation_attempt_idempotency.sql` enforces one verified signed worker-result envelope per tenant-scoped attempt.
23. `023_tenant_validation_dispatch_ledger.sql` adds a tenant-scoped signed-manifest dispatch ledger with immutable attempt identity and fail-closed delivery state transitions.
24. `024_validation_dispatch_proposed_job_guard.sql` requires every dispatch to bind to the exact current proposal and patch digest while the job remains proposed.
25. `025_validation_dispatch_role_authority.sql` enforces the scheduler/collector result-state authority boundary in the database trigger.
26. `026_postgres_validation_queue.sql` adds a tenant-isolated PostgreSQL broker queue with opaque immutable messages, idempotent attempt keys, SKIP LOCKED leasing, bounded redelivery leases, and explicit acknowledgements.
27. `027_approval_requires_passed_validation.sql` requires passed evidence for the exact proposal and patch and no active dispatch before human approval; rejection remains available without validation.
28. `028_tenant_code_analysis.sql` adds append-only, tenant-scoped CodeEvolve analysis records containing deterministic findings and a source digest, but never the submitted source text.
29. `029_tenant_api_key_auth_lookup.sql` adds the scoped SECURITY DEFINER credential lookup required by the non-owner runtime role under forced RLS.
30. `030_worker_runtime_least_privilege_grants.sql` applies column- and table-scoped dispatch/queue grants to separately provisioned scheduler, collector, and queue-consumer roles; it never grants worker-control access to `omnis_app`.
31. `031_worker_nonce_and_evidence_grants.sql` grants the scheduler its tenant-scoped one-time nonce capabilities and the collector its append-only validation-evidence and audit-chain capabilities.
32. `032_circleci_attempt_pipeline_dispatch.sql` adds a forced-RLS, one-reservation-per-attempt ledger mapping an existing OMNIS attempt to a CircleCI pipeline UUID; only the separately provisioned scheduler receives bounded transition privileges.
33. `033_circleci_github_app_project_slug.sql` widens the CircleCI project slug constraint for GitHub App projects.
34. `034_validation_artifact_attempt_authorizer.sql` adds boolean-only attempt-scoped authorization for the dedicated artifact service.
35. `035_scheduler_artifact_upload_slots.sql` adds prepared-attempt scheduler upload authorization and per-artifact credential replay slots.
36. `036_validation_artifact_receipts.sql` adds immutable tenant-scoped receipt evidence and a scheduler-only SECURITY DEFINER gate that commits both verified artifact receipts before publication.
37. `037_verify_validation_artifact_receipts.sql` adds a boolean-only artifact-service capability that checks each worker download against its durable receipt.
38. `038_worker_credential_replay_protection.sql` adds an atomic, durable one-use token-ID gate for signed worker claim credentials; bearer tokens are never persisted.
39. `039_circleci_worker_claim_by_attempt.sql` adds a function-only, single-attempt claim capability for CircleCI workers and a dedicated NOLOGIN group role; no worker-control table grants are added.
40. `040_validation_runtime_login_roles.sql` creates separate LOGIN identities for the existing scheduler, queue-consumer, collector, artifact-service, and CircleCI claim capability groups without assigning passwords in the migration. Credentials are provisioned out-of-band; each login inherits only its matching NOLOGIN capability group. A later catalog check may show provisioned password hashes, so do not describe these roles as permanently passwordless. Migration 040 refuses to adopt any pre-existing login name so unknown memberships, object ownership, and ACLs cannot be silently inherited; audit and remediate collisions before applying it.
41. `041_validation_dispatch_claim_login.sql` creates a separate NOLOGIN dispatch-claim capability and LOGIN identity without assigning a password in the migration. It grants only tenant/principal/membership reads needed by forced RLS, dispatch SELECT, column-scoped updates to `state` and `started_at`, and execution of the one-time worker-credential consumption function. It refuses to adopt either role name if already present. The production catalog currently shows a non-null password hash for this LOGIN role; the value was not read. This does not prove that a corresponding service DSN is installed or that the isolated service is deployed.

Example:

```sh
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 001_evidence_and_audit.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 002_ledger_immutability.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 003_audit_event_canonical_payload.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 004_evidence_idempotency.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 005_case_insensitive_source_uri.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 006_tenant_identity.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 007_tenant_evidence.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 008_identity_row_security.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 009_tenant_bound_credentials.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 010_tenant_audit.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 011_tenant_decision_rules.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 012_tenant_assistant_conversations.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 013_tenant_usage_metering.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 014_tenant_usage_policy_member_reads.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 015_tenant_audit_active_actor.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 016_tenant_evidence_and_rules_active_actor.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 017_tenant_lifecycle_storage_rls.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 018_tenant_engineering_jobs.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 019_tenant_engineering_validation_evidence.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 020_engineering_validation_parent_lock.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 021_tenant_validation_nonce_registry.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 022_verified_validation_attempt_idempotency.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 023_tenant_validation_dispatch_ledger.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 024_validation_dispatch_proposed_job_guard.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 025_validation_dispatch_role_authority.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 026_postgres_validation_queue.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 027_approval_requires_passed_validation.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 028_tenant_code_analysis.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 029_tenant_api_key_auth_lookup.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 030_worker_runtime_least_privilege_grants.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 031_worker_nonce_and_evidence_grants.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 032_circleci_attempt_pipeline_dispatch.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 033_circleci_github_app_project_slug.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 034_validation_artifact_attempt_authorizer.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 035_scheduler_artifact_upload_slots.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 036_validation_artifact_receipts.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 037_verify_validation_artifact_receipts.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 038_worker_credential_replay_protection.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 039_circleci_worker_claim_by_attempt.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 040_validation_runtime_login_roles.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 041_validation_dispatch_claim_login.sql
psql "$OMNIS_DATABASE_URL" -v ON_ERROR_STOP=1 -f 042_circleci_dispatch_principal_scope.sql
```

Migration 004 intentionally contains `CREATE INDEX CONCURRENTLY` and must not be wrapped in an explicit transaction. If an interrupted concurrent index build leaves an invalid index, inspect `pg_index.indisvalid`, drop that invalid index with `DROP INDEX CONCURRENTLY omnis.evidence_idempotency_key_uq`, and rerun migration 004.

Migration 005 wraps its constraint replacement in one transaction. If validation finds legacy rows with non-HTTP(S) URIs, the transaction rolls back and the original constraint remains in place; clean those rows before retrying.

Set `OMNIS_DATABASE_URL` only after all forty-two migrations have completed. This switches both evidence and audit storage from their local fallback implementations to PostgreSQL. During a rolling deployment, drain old application instances before relying on the durable audit chain; older instances do not write to PostgreSQL.

## Application-role provisioning

The migrations deliberately do not create or guess deployment roles. Provision a dedicated non-owner application role through your deployment's secret and role-management process. Grant only the operations the application needs, for example:

```sql
GRANT USAGE ON SCHEMA omnis TO omnis_app;
GRANT SELECT, INSERT ON omnis.evidence TO omnis_app;
GRANT USAGE, SELECT ON SEQUENCE omnis.evidence_sequence_seq TO omnis_app;
GRANT SELECT, INSERT ON omnis.audit_event TO omnis_app;
GRANT USAGE, SELECT ON SEQUENCE omnis.audit_event_sequence_seq TO omnis_app;
```

Do not grant table ownership, UPDATE, DELETE, TRUNCATE, schema CREATE, or migration privileges to the runtime role. Confirm the generated sequence names in the target database before applying grants. The database owner and superusers can still bypass ordinary application protections; use separate ownership and runtime roles.

Migration 003 leaves `event_json` nullable to permit schema rollout over databases with existing audit rows. Existing rows without canonical bodies deliberately fail closed during full audit verification; reconcile or migrate those records before enabling PostgreSQL audit mode.

After migrations 006-029, provision the API runtime role with the following
least-privilege grants. This is the ordinary OMNIS API role only; it is not
the migration owner, provisioning role, scheduler, queue consumer, or validation
collector.

```sql
GRANT USAGE ON SCHEMA omnis TO omnis_app;

GRANT SELECT, INSERT ON omnis.evidence TO omnis_app;
GRANT USAGE, SELECT ON SEQUENCE omnis.evidence_sequence_seq TO omnis_app;
GRANT SELECT, INSERT ON omnis.audit_event TO omnis_app;
GRANT USAGE, SELECT ON SEQUENCE omnis.audit_event_sequence_seq TO omnis_app;

GRANT SELECT ON omnis.tenant TO omnis_app;
GRANT SELECT, INSERT, UPDATE ON omnis.tenant_membership TO omnis_app;
GRANT SELECT, INSERT ON omnis.api_credential TO omnis_app;
GRANT UPDATE (revoked_at) ON omnis.api_credential TO omnis_app;
GRANT SELECT, INSERT, UPDATE ON omnis.principal TO omnis_app;

GRANT SELECT, INSERT ON omnis.tenant_evidence TO omnis_app;
GRANT USAGE, SELECT ON SEQUENCE omnis.tenant_evidence_sequence_seq TO omnis_app;
GRANT SELECT, INSERT ON omnis.tenant_audit_event TO omnis_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON omnis.tenant_decision_rule TO omnis_app;

GRANT SELECT, INSERT ON omnis.tenant_assistant_conversation TO omnis_app;
GRANT UPDATE (message_count, updated_at) ON omnis.tenant_assistant_conversation TO omnis_app;
GRANT SELECT, INSERT ON omnis.tenant_assistant_message TO omnis_app;

GRANT SELECT ON omnis.tenant_usage_policy TO omnis_app;
GRANT SELECT, INSERT, UPDATE ON omnis.tenant_usage_minute TO omnis_app;
GRANT SELECT, INSERT ON omnis.tenant_usage_event TO omnis_app;

GRANT SELECT, INSERT, UPDATE ON omnis.tenant_engineering_job TO omnis_app;
GRANT SELECT, INSERT ON omnis.tenant_code_analysis TO omnis_app;

GRANT EXECUTE ON FUNCTION omnis.has_active_validation_dispatch(UUID, UUID) TO omnis_app;
GRANT EXECUTE ON FUNCTION omnis.authenticate_api_credential(TEXT, UUID, TEXT) TO omnis_app;
```

Do not grant the API role access to validation evidence, nonce registries,
dispatch queues, or worker-control tables. Those capabilities belong to
separately provisioned services described below. Do not grant table ownership,
DELETE or TRUNCATE on append-only ledgers, broad credential UPDATE, schema
CREATE, migration privileges, or BYPASSRLS. The API runtime must connect as
`omnis_app`, with tenant and principal context set transaction-locally by the
application. Revoke broad table, sequence, and default privileges before
applying this allowlist; additive grants do not neutralize earlier broad grants.

Migration 009 binds credentials to the tenant in which they were issued.
Existing credentials are automatically backfilled only when their principal has
exactly one membership. Before applying it, inspect ambiguous credentials:

```sql
SELECT c.credential_id, c.principal_id, count(m.tenant_id) AS memberships
FROM omnis.api_credential c
LEFT JOIN omnis.tenant_membership m ON m.principal_id = c.principal_id
GROUP BY c.credential_id, c.principal_id
HAVING count(m.tenant_id) <> 1;
```

A principal-level token from the previous schema could authenticate against every
tenant where that principal had a membership. Therefore credentials with zero or
multiple memberships cannot be safely assigned automatically. Revoke/delete those
legacy credential rows after reviewing the report, then apply migration 009 and
issue new tenant-bound credentials. Do not reuse one legacy token across tenants.
After migration 009, every remaining credential is bound to one tenant and cannot
authenticate against another tenant even if the principal belongs to both.


## Tenant usage metering and limits

Apply migration `013_tenant_usage_metering.sql` after migration 012. Tenant assistant
message submissions are recorded as one request unit before provider execution.
Provider token usage is not inferred or fabricated; token-level metering can be added
when the provider adapter exposes verified usage metadata.

The rolling-minute rate limit defaults to 30 assistant requests per tenant per minute.
Set `OMNIS_TENANT_ASSISTANT_RPM` to a positive integer to change the platform limit.
Rate-limit attempts are recorded as rejected usage events and return HTTP 429 before
the provider is called. The counter and usage event are committed with the tenant audit
event in one transaction.

Monthly quotas are explicit per-tenant policy rows. No policy row, or a NULL limit,
means unlimited monthly assistant requests; a limit of zero blocks all assistant
requests. Configure a tenant quota using a database-owner connection:

```sql
BEGIN;
SELECT set_config('omnis.tenant_id', '<tenant-uuid>', true);
SELECT set_config('omnis.principal_id', '<owner-principal-uuid>', true);
INSERT INTO omnis.tenant_usage_policy (tenant_id, monthly_request_limit, updated_by)
VALUES ('<tenant-uuid>', 10000, '<owner-principal-uuid>')
ON CONFLICT (tenant_id) DO UPDATE
SET monthly_request_limit = EXCLUDED.monthly_request_limit,
    updated_by = EXCLUDED.updated_by,
    updated_at = now();
COMMIT;
```

The runtime role can read but cannot modify quota policy. Monthly quota rejections
are persisted and return HTTP 429. `GET /v1/tenant/usage` returns the selected
tenant's current calendar-month usage summary and requires `usage:read`. Usage
events, minute counters, and policy reads are protected by forced RLS.


## Engineering proposal and validation evidence storage

Migration 018 adds the tenant-scoped proposal ledger. The application role may read, create, and record the one-way human decision on proposals; it must not receive DELETE or TRUNCATE privileges. Migration 019 adds immutable validation evidence. Do not grant the validation table to `omnis_app`: provision a separate, non-owner validation-worker role only after the worker host and execution boundary have been independently secured.

The dedicated worker role requires `USAGE` on schema `omnis`; `SELECT` on `tenant_engineering_job`, `tenant`, `principal`, and `tenant_membership`; and `SELECT, INSERT` on `tenant_engineering_validation`. It must not receive UPDATE, DELETE, TRUNCATE, ownership, schema CREATE, or BYPASSRLS. The worker sets transaction-local `omnis.tenant_id` and `omnis.principal_id` before reading the proposal or inserting evidence. Migration 020 locks the parent proposal row with `FOR SHARE` during evidence insertion; this conflicts with the reviewer transaction's row update and prevents an approval/rejection race from invalidating the proposed-state check before evidence commit.


### Signed validation nonce provisioning

Migration 021 creates a forced-RLS nonce registry. The scheduler inserts one row
for each attempt before dispatch, storing only the lowercase SHA-256 digest of the
raw manifest nonce. Bind each row to its tenant, attempt UUID, worker audience,
and expiry. Never store or log the raw nonce.

Provision separate non-owner scheduler and collector roles; do not grant either
role to `omnis_app` or the sandbox. Both roles need `USAGE` on schema `omnis`
and read access to the identity relations used by the RLS policies. The scheduler
registers and consumes each nonce before publishing its signed manifest, so it
needs `SELECT, INSERT`, column-level `UPDATE (consumed_at)`, and EXECUTE on the
invoker-rights consume function. The result collector does not consume nonces
and must not receive nonce-table privileges:

```sql
GRANT USAGE ON SCHEMA omnis TO omnis_validation_scheduler, omnis_validation_collector;
GRANT SELECT ON omnis.tenant, omnis.principal, omnis.tenant_membership,
  omnis.tenant_engineering_job
  TO omnis_validation_scheduler, omnis_validation_collector;
GRANT SELECT, INSERT ON omnis.tenant_validation_nonce TO omnis_validation_scheduler;
GRANT UPDATE (consumed_at) ON omnis.tenant_validation_nonce TO omnis_validation_scheduler;
GRANT EXECUTE ON FUNCTION omnis.consume_tenant_validation_nonce(UUID, UUID, TEXT, TEXT)
  TO omnis_validation_scheduler;
```

The scheduler must set transaction-local `omnis.tenant_id` and
`omnis.principal_id` for an active, authorized service principal. The scheduler
calls the consume function after registering and signing the manifest but before
the dispatch can be persisted or published. A true result means exactly one
unexpired matching row was consumed; false means missing, mismatched, expired,
or already-consumed. Concurrent replay attempts serialize on the row update,
so at most one can return true. The function is SECURITY INVOKER and does not
bypass RLS. The collector verifies the signed manifest and worker result using
its independent keyrings; it does not need the nonce registry. Retention/purge must be a separately
reviewed owner-operated maintenance process; runtime roles receive no DELETE,
TRUNCATE, ownership, or BYPASSRLS privileges.


The `omnis.postgres_validation_nonce.PostgresValidationNonceRegistry` adapter
implements the scheduler nonce boundary. The trusted issuer calls
`register(...)` before signing/dispatching, then supplies
`registry.consumer(...)` to its own `verify_manifest(..., consume_nonce=...)`
step before the dispatch ledger is prepared. The callback hashes the presented
nonce, locks the matching tenant/attempt/audience row, requires the stored expiry
to equal the signed manifest expiry, and invokes the database's atomic consume
function. The raw nonce is never persisted. Configure the adapter only with the
dedicated scheduler DSN; the result collector verifies signed envelopes
independently and receives no nonce-table privileges. Never reuse ordinary API
or sandbox database credentials.


## Verified worker-result collection

The collector adapter verifies the scheduler-signed manifest and worker-signed
result against out-of-band Ed25519 key registries, checks worker identity,
audience, profile allowlist, manifest digest, attempt binding, and execution
window, then writes both signed envelopes into the immutable validation report.
The database independently checks the proposal digest, patch digest, and report
hash. Migration 022 adds a tenant-scoped unique attempt index; collector retries
return the existing record only when the signed evidence is byte-for-byte
equivalent at the JSON data-model level.

Run the collector with a dedicated non-owner principal pinned in trusted service
configuration and active in the target tenant. It needs SELECT on tenant,
principal, membership, engineering-job, and engineering-validation tables;
INSERT on engineering validation; and SELECT/INSERT on tenant audit events.
These identity-table reads are required by the validation and audit RLS policy
subqueries. The adapter sets transaction-local tenant/principal context from
trusted configuration. Do not accept the collector principal from a request and
do not grant validation INSERT to the public API role. The collector
does not approve a proposal or write Git refs; a separate human decision remains
required and the database rejects evidence insertion once the job is no longer
in proposed state.


Migration 023 intentionally creates no login roles or passwords. Provision separate non-owner `omnis_validation_scheduler` and `omnis_validation_collector` roles through the deployment's secret and role-management process. Migration 030 grants the scheduler `SELECT, INSERT, UPDATE` on `omnis.tenant_validation_dispatch` and the collector `SELECT` plus column-level `UPDATE (state, completed_at)` on that table. The scheduler also receives the queue-publisher/reaper privileges described below. Both roles need SELECT on tenant, principal, membership, and engineering-job identity relations. Migration 031 grants the scheduler nonce registration/consumption permissions and the collector validation-evidence and audit-chain permissions. Both must set transaction-local `omnis.tenant_id` and `omnis.principal_id` so forced RLS can verify active membership. Do not grant dispatch-table access to the worker VM or tenant-facing API role, and do not grant either role ownership, BYPASSRLS, or superuser privileges.

Migration 024 takes a parent-row `FOR SHARE` lock while creating a dispatch, requires the engineering job to remain `proposed`, and checks that the signed manifest tenant/job/attempt/worker audience and proposal/patch digests match the persisted job. This serializes dispatch creation against the one-way human decision transition; decided jobs cannot start new validation attempts.

For least privilege, use `GRANT SELECT, INSERT, UPDATE ON omnis.tenant_validation_dispatch TO omnis_validation_scheduler` and `GRANT SELECT ON omnis.tenant_validation_dispatch TO omnis_validation_collector; GRANT UPDATE (state, completed_at) ON omnis.tenant_validation_dispatch TO omnis_validation_collector`. Migration 025 moves the result-state authority check into the PostgreSQL transition trigger. When connected as `omnis_validation_scheduler`, direct updates to `passed`, `failed`, or `blocked` are rejected even if the scheduler has table-level UPDATE. When connected as `omnis_validation_collector`, only `running` to one of those signed result states is accepted. Operational terminal transitions remain scheduler-owned. Deployments must connect the respective adapters using these exact database role names; role membership, table grants, and RLS remain independently required. The trigger is defense in depth and does not replace non-owner roles or least-privilege grants.


## Durable validation dispatch queue

Migration 026 creates `omnis.tenant_validation_dispatch_queue`, a PostgreSQL-backed
at-least-once queue for the six-field opaque dispatch envelope. It does not store
signed manifests, source snapshots, patches, commands, environment variables, or
credentials. The queue row is bound by a foreign key to the durable dispatch
ledger, and an insert trigger takes a `FOR SHARE` lock on the parent dispatch
while requiring an exact match for tenant, attempt, job, worker, manifest digest,
and the `publishing` state. This prevents a queue envelope from being attached
to a different attempt or inserted outside the publisher's durable transition.
Its payload identity is immutable. Queue consumers lease rows with
`FOR UPDATE SKIP LOCKED`; expired leases can be delivered again. A message is
visible to consumers only while its dispatch ledger row is in `published` state
and the worker, attempt, and manifest digest still match.

The queue is not the worker authorization boundary. A delivery must be submitted
to the authenticated `POST /v1/internal/validation/dispatch/claim` endpoint.
That endpoint verifies the independent short-lived worker credential and uses
the dispatch ledger's atomic `published -> running` transition. The queue lease
must remain active throughout execution: the consumer renews it with the exact
lease token while the worker is running, and acknowledges only after the signed
result collector has committed a terminal dispatch/evidence state. Acknowledge
after claim alone would hide a later worker crash from recovery.

If the worker or consumer crashes before claim, the lease expires and the still
published message can be redelivered. If the dispatch is already running when
the lease expires, the scheduler-only reap_expired_leases operation takes queue
and dispatch row locks, atomically moves the attempt to infrastructure_error,
and acknowledges the expired delivery. A late worker result is rejected because
the dispatch is no longer running. A retry requires a fresh attempt UUID, nonce,
signed manifest, and queue message. If the result collector already committed a
terminal state before the lease expired, the reaper acknowledges the queue row
without changing the signed result.

The `omnis.postgres_validation_queue.PostgresValidationQueue` adapter implements
the publisher's `ValidationQueue.publish` contract and adds `receive`, `renew`,
`acknowledge`, `release`, and `reap_expired_leases` operations. Renewals are
bounded to 5-300 seconds and fail after the lease expires or its token changes.
Acknowledge is permitted only after the dispatch reaches a terminal state;
release is permitted only while the dispatch is still `published`. Release only
before sending a claim request or after a definitive response proving no claim
occurred. On timeout or any ambiguous transport outcome, do not release: keep
renewing while the worker is active, or let the lease expire so the reaper can
fail closed. Construct one instance per trusted tenant/principal scope. The
worker must not receive the queue DSN. A separate queue-consumer service uses
its own active tenant service principal to lease messages, forward the opaque
envelope over the authenticated worker transport, maintain the lease during
execution, and acknowledge only after terminal result collection.

Provision the non-owner `omnis_validation_queue_consumer` role separately; migration 030 does not create roles, login attributes, or passwords. When that role exists, migration 030 grants `USAGE` on schema `omnis`, `SELECT` on tenant/principal/membership and the dispatch ledger, `SELECT` on `tenant_validation_dispatch_queue`, and column-level queue `UPDATE (available_at, lease_owner, lease_token, lease_expires_at, delivery_count, acked_at)` to lease, release, renew, and acknowledge messages. The scheduler receives the same bounded queue-update columns plus `SELECT, INSERT` on the queue and `SELECT, INSERT, UPDATE` on the dispatch ledger so it can publish and reap expired leases. The collector receives only `SELECT` and column-level `UPDATE (state, completed_at)` on the dispatch ledger, plus `SELECT, INSERT` on the immutable validation-evidence and audit-event tables and sequence access for the audit event identity. Both scheduler and queue consumer must have active tenant membership and transaction-local tenant/principal context for forced RLS. Do not grant table ownership, DELETE, TRUNCATE, schema CREATE, BYPASSRLS, or superuser privileges.


## Tenant CodeEvolve analysis

Migration 028 adds an append-only `omnis.tenant_code_analysis` ledger.
The OMNIS API stores only the source SHA-256, relative filename, normalized
language, deterministic static findings, and actor/timestamp metadata. Submitted
source text is not retained. The API runtime needs `SELECT, INSERT`
on this table and active tenant membership; no UPDATE, DELETE, TRUNCATE,
ownership, BYPASSRLS, or schema CREATE privileges are required. The table uses
forced RLS and a database trigger rejects updates and deletes.

Apply migration 028 after 027, then apply migrations 029, 030, and 031. Add the following least-privilege grant to the
existing application-role provisioning step:

```sql
GRANT SELECT, INSERT ON omnis.tenant_code_analysis TO omnis_app;
GRANT EXECUTE ON FUNCTION omnis.authenticate_api_credential(TEXT, UUID, TEXT) TO omnis_app;
```

The CodeEvolve bridge is available at `POST /v1/tenant/code-analysis`
and `GET /v1/tenant/code-analysis`. The POST route requires the
existing `engineering:propose` and `governance:execute`
permissions; listing requires `engineering:read`. Analysis is
non-executing and suggestion-only: it does not rewrite source, calculate
unsupported quality scores, or substitute mock results when a model is absent.


### Migration 029 — RLS-safe API credential authentication

Migration `029_tenant_api_key_auth_lookup.sql` adds the narrowly scoped
`omnis.authenticate_api_credential(text, uuid, text)` SECURITY DEFINER lookup.
It is owned by the migration owner (which must have BYPASSRLS), uses a fixed
`search_path`, sets `row_security=off` so policy conflicts fail closed,
returns only the authenticated identity projection, and revokes execution from
PUBLIC. Grant EXECUTE to the non-owner API role:

```sql
GRANT EXECUTE ON FUNCTION omnis.authenticate_api_credential(TEXT, UUID, TEXT) TO omnis_app;
```

Do not grant `BYPASSRLS`, table ownership, or broad credential-table UPDATE
to the API role. The migration owner and runtime role must remain separate.
The credential lookup checks the token digest, selected tenant, token prefix,
expiry, revocation, and active principal/membership/tenant state.


### CircleCI per-attempt pipeline dispatch ledger

Migration 032 adds a provider-specific mapping for an existing tenant validation
attempt. It is separate from the generic dispatch ledger and queue: one tenant/
attempt pair can reserve only one CircleCI pipeline dispatch. Immutable project,
pipeline-definition, checkout/config source and ref, snapshot/patch digests, and
request fingerprint are stored with the reservation. The pipeline UUID is stored
only after a structurally valid provider acknowledgement or an authenticated
reconciliation of an uncertain outcome.

The state machine is `prepared -> triggering -> triggered`, with definitive
rejection recorded as `rejected` and ambiguous outcomes recorded as
`uncertain`. An uncertain reservation cannot be triggered again; reconciliation
must prove a unique matching pipeline before it can be marked triggered. The
migration does not call CircleCI, provision infrastructure, create roles, or
install credentials. The separately provisioned scheduler receives only
SELECT/INSERT and column-scoped UPDATE privileges. The table uses forced RLS
and active tenant/principal membership policies. Do not grant access to
`omnis_app`, the collector, queue consumer, or worker.


### Migration 033 — CircleCI GitHub App project slug compatibility

Migration 033 widens the migration-032 project-slug constraint to accept CircleCI's GitHub App slug form `circleci/{organization UUID}/{project UUID}` while retaining supported legacy VCS slug forms. This is required for the recommended Pipeline Run API on GitHub App projects. It changes no dispatch state, permissions, credentials, or runtime settings.


### Migration 034 — attempt-scoped artifact transfer authorization

Migration 034 creates
`omnis.authorize_validation_artifact_transfer(uuid, text)`, a
SECURITY DEFINER boolean capability for the dedicated artifact service. It
requires the migration owner to have BYPASSRLS because the dispatch ledger
uses FORCE ROW LEVEL SECURITY. The function has a fixed search_path,
`row_security=off`, and no tenant/job output. It returns true only when the
attempt UUID identifies exactly one row across all tenants, its worker ID
matches, and its state is `published` or `running`. Requiring one global
match closes the ambiguity created by the ledger's tenant-scoped unique
constraint on (tenant_id, attempt_id).

Provision the separate non-owner
`omnis_validation_artifact_service` login before applying migration 034;
the migration grants it schema USAGE and function EXECUTE when it exists.
If provisioned afterward, apply those grants explicitly. The role must have
`NOSUPERUSER NOBYPASSRLS` and must not receive dispatch-table SELECT,
table ownership, or role membership. The Python adapter
`omnis.validation_artifact_authorizer.PostgresValidationArtifactAuthorizer`
uses only this boolean function and propagates database failures so the HTTP
boundary fails closed. The artifact router remains opt-in and is not mounted
by default.

### Migration 035 — prepared-attempt scheduler artifact ingress

Migration 035 adds the private `omnis.validation_scheduler_artifact_upload_slot` table and the boolean-only SECURITY DEFINER function `omnis.consume_validation_scheduler_artifact_upload(uuid, uuid, text, text, timestamptz)`. The function locks every dispatch row matching the tenant-scoped attempt UUID, requires exactly one global match assigned to the credential's worker in `prepared` state, and atomically consumes one `(token_id, artifact_name)` slot. A short-lived scheduler credential can upload `snapshot.tar` and `patch.diff` once each; replaying either artifact slot is rejected. Only the token UUID and bounded slot metadata are stored, never the bearer credential.

The function is owned by the privileged migration owner, uses a fixed search path and `row_security=off`, returns no tenant/job identifiers, and is executable only by the separately provisioned non-owner `omnis_validation_artifact_service` role. That role must not receive direct dispatch-ledger or upload-slot table access, BYPASSRLS, ownership, or superuser privileges. Apply migration 035 after provisioning that role, or explicitly grant schema USAGE and function EXECUTE afterward. The opt-in `omnis.validation_scheduler_artifact_service.create_scheduler_artifact_upload_router` exposes the distinct `/v1/scheduler/attempts/{attempt_id}/artifacts/{artifact_name}` path; do not route scheduler credentials through the worker artifact endpoint. This ingress remains unmounted by default and does not enable worker execution.


### Migration 036 — durable scheduler artifact receipts

Migration 036 creates the forced-RLS, append-only
`omnis.tenant_validation_artifact_receipt` ledger and the narrow
`omnis.record_validation_scheduler_artifact_receipts(uuid, uuid, uuid, jsonb)`
SECURITY DEFINER capability. It accepts exactly one verified receipt for each
of `snapshot.tar` and `patch.diff`, checks the active tenant/principal context,
requires the dispatch to remain `prepared`, and locks that dispatch row so
receipt commit serializes against publication. The table is not directly
readable or writable by the scheduler or API role; the scheduler receives only
EXECUTE on the function. The migration owner must have BYPASSRLS and must remain
separate from all runtime roles. If `omnis_validation_scheduler` is provisioned
after migration 036, explicitly grant schema USAGE and function EXECUTE to that
role. The scheduler uploads both artifacts, validates the HTTPS receipts, and
commits both receipt rows before the orchestrator can publish the queue message.
A failed or ambiguous receipt commit leaves the attempt unpublished and unusable;
reconcile it rather than reusing the attempt.


### Migration 037 — verify receipts on worker download

Migration 037 adds
`omnis.authorize_validation_artifact_receipt(uuid, text, text, text, bigint)`,
a boolean-only SECURITY DEFINER capability for the dedicated artifact-service
role. For every worker download, the artifact service supplies the authenticated
worker, attempt, artifact name, and the digest/size it just read from immutable
storage. The function returns true only when exactly one globally unique
published/running dispatch and exactly one persisted receipt match all of those
fields. It exposes no tenant or job data and grants no direct receipt-table or
dispatch-table access. The migration owner must have BYPASSRLS; if the artifact
service role is provisioned after migration 037, explicitly grant schema USAGE
and function EXECUTE. The HTTP download route fails closed on a mismatch or a
receipt-ledger outage.


### Migration 038 — one-time worker claim credentials

Migration 038 stores only the random UUID and expiry of a worker claim credential.
The SECURITY DEFINER function `omnis.consume_validation_worker_credential(uuid, timestamptz)`
atomically inserts the token ID and returns true exactly once. It rejects null,
expired, and overlong claims; duplicate IDs return false. The function exposes
no worker, tenant, or dispatch data and stores no bearer token. The migration
owner must have BYPASSRLS and remain separate from runtime roles. When
`omnis_validation_scheduler` exists, it receives only schema USAGE and EXECUTE
on this function; it receives no direct table privileges. This preserves the
separation from `omnis_app` and the worker. The claim router refuses to start unless
a durable replay guard is configured, and consumes the token only after
cryptographic, audience, worker, attempt, and expiry validation. Deployments
must apply migration 038 and configure `PostgresWorkerCredentialReplayGuard`
before mounting the claim route. The consume function opportunistically removes up to 500 token rows that
expired more than one day ago on each call, keeping retention bounded without
a separate cleanup credential or direct table grant.


### Migration 039 — CircleCI attempt-only worker claim

Migration 039 creates the NOLOGIN `omnis_validation_worker_claim` capability
role and a SECURITY DEFINER function that atomically claims exactly one
published dispatch by the OIDC-bound attempt UUID and authenticated worker ID.
The function fails closed if the attempt/worker pair is absent or ambiguous,
and checks that the immutable manifest payload matches the persisted tenant,
job, attempt, and worker audience. The capability role receives EXECUTE on
this function and on the migration-038 replay-consumption function only; it
receives no SELECT/UPDATE access to dispatch or queue tables. A separately
provisioned LOGIN role must be granted membership in this NOLOGIN group and
used only by the dedicated CircleCI claim endpoint.


42. `042_circleci_dispatch_principal_scope.sql` persists the scheduler principal on each CircleCI dispatch, tightens forced RLS to that principal, and adds a narrow SECURITY DEFINER resolver. The resolver returns only the active tenant/principal for a verified attempt, pinned project, pipeline definition, and worker identity. It refuses unresolved pre-existing dispatch rows, enforces immutable principal ownership, and creates the function-only `omnis_validation_circleci_exchange_login` identity, which inherits a NOLOGIN capability group with EXECUTE only on the two narrow resolver/authorization functions and no direct tenant-table privileges. Production dispatch ledgers were empty when this additive migration was prepared; reconcile any non-empty rows before applying it.
