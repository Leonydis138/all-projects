# OMNIS CircleCI per-attempt dispatch design

**Status (2026-12-13):** migrations 032–042 and the one-shot trigger/ledger adapters, CircleCI pipeline/workflow/job lineage verification, scheduler publisher wiring (PR #445), and fail-closed OIDC credential exchange (PR #450) are implemented with contract tests. PR #456 moved exchange, claim, result, and artifact routes into isolated ASGI service entry points outside the general API. PR #459 added the one-attempt CircleCI machine job and worker runtime; PR #460 added the Docker-daemon preflight; PR #462 hardened worker control-plane redirects; PR #463 hardened the live probe. Migrations 040, 041, and 042 are applied in production. A read-only production catalog check confirms that all seven dedicated LOGIN roles have non-null password hashes (values not read), each inherits only its matching NOLOGIN capability group, and none has direct table grants in the `omnis` schema. This reflects out-of-band credential provisioning; it does not prove that the matching service DSNs are installed or that the services are deployed. Render's service-level environment listing does not expose linked environment-group variables, so worker/exchange DSN placement remains unverified; the workspace currently has only the general `omnis-api-p51m` web service and no dedicated worker services. Do not place worker or exchange DSNs in the general API environment. Migration 042 persists immutable scheduler-principal ownership on CircleCI dispatches, enforces principal-scoped RLS, and gives the function-only `omnis_validation_circleci_exchange_login` identity EXECUTE only on two narrow SECURITY DEFINER lookup functions, with no direct tenant-table grants. Draft PR #499 adds a fail-closed service topology, operator scheduler CLI, and a separate one-attempt queue-consumer image/worker-host Compose bootstrap; draft PR #502 versions the deployed edge proxy. Neither PR has been merged or deployed. The scheduler, exchange, claim, result, artifact, and queue-consumer services remain disabled until their isolated credentials, CircleCI context, pinned project configuration, artifact storage, and disposable worker host are provisioned. The one-attempt job requires explicit machine-credit acknowledgement. No OCI VM/provider adapter has been provisioned; provider-side TTL enforcement, guaranteed teardown, live-provider execution, cancellation/reaper reconciliation, and end-to-end operational acceptance remain outstanding.

**Scope:** define the missing CircleCI-specific dispatch layer between the existing OMNIS validation scheduler and CircleCI's GitHub App pipeline-run API. This document deliberately does not replace the existing tenant validation dispatch ledger or PostgreSQL queue.

## 1. Existing architecture and the actual gap

The repository already has these distinct components:

- Migration 023: `omnis.tenant_validation_dispatch`, the tenant-scoped, single-use signed-manifest attempt ledger.
- Migration 026: `omnis.tenant_validation_dispatch_queue`, the durable opaque queue for local/consumer delivery.
- `ValidationDispatchPublisher`: provider-neutral publish boundary with fail-closed ambiguity handling.
- `CircleCIOIDCVerifier`: V2/V3 JWT verification; V3 pins checkout source/ref and pipeline-config source/ref.
- `CircleCIAttemptCredentialExchange`: callback-based exchange of a verified CircleCI identity for a short-lived attempt-bound credential.

The missing component is not another generic validation-attempt ledger. It is a **CircleCI pipeline dispatch record** that maps exactly one existing OMNIS attempt to exactly one CircleCI pipeline invocation, records the external pipeline identity, and provides authoritative state for OIDC authorization.

Migration 032 adds that provider-specific record while preserving the generic validation dispatch ledger and queue. Do not overload `tenant_validation_dispatch` with CircleCI-specific fields, and do not treat the generic queue row as proof that a CircleCI pipeline was created.

## 2. Proposed migration 032 contract

Proposed filename: `032_circleci_attempt_pipeline_dispatch.sql`.

Proposed table: `omnis.tenant_circleci_pipeline_dispatch`.

The migration is additive and preserves the existing dispatch ledger. It does not create login roles, passwords, API tokens, or deployment credentials.

### Identity and immutable request fields

Each row should contain:

- Internal row UUID.
- `tenant_id` and `attempt_id`, referencing the exact existing `tenant_validation_dispatch(tenant_id, attempt_id)` pair.
- Expected CircleCI project UUID and exact project slug (for this repository, `gh/Leonydis138/all-projects`).
- Pipeline definition UUID and exact checkout/config source and ref.
- Immutable snapshot SHA-256 and patch SHA-256.
- A canonical request fingerprint over the immutable, non-secret trigger request.
- Trigger state and timestamps.
- CircleCI pipeline UUID once confirmed.
- Bounded normalized failure/reconciliation code; never raw HTTP response bodies, bearer tokens, or secrets.

Required constraints:

- Unique `(tenant_id, attempt_id)`: no second CircleCI trigger reservation for the same OMNIS attempt.
- Unique non-null CircleCI pipeline UUID.
- Foreign key to the existing tenant-scoped dispatch attempt.
- Canonical lowercase 64-character SHA-256 checks.
- Canonical UUID checks through PostgreSQL UUID types.
- Forced RLS with active tenant/principal membership checks, matching the existing dispatch/queue policy conventions.
- Immutable request identity and monotonic state transitions enforced by a database trigger.
- No UPDATE/DELETE/TRUNCATE capability for ordinary `omnis_app` or the worker.

### State machine

Use explicit states:

`prepared → triggering → triggered`

Definitive rejection may transition to `rejected`. A timeout, connection reset after request transmission, malformed response, or lost acknowledgement must transition to `uncertain` (or remain visibly unresolved if the database is unavailable).

Never automatically transition `uncertain → triggering`. CircleCI's trigger endpoint does not provide a documented idempotency key in this design; repeating a request can create duplicate paid machine jobs. Recovery must reconcile the external pipeline before any operator-approved fresh attempt is created.

A row in `triggered` requires a valid CircleCI pipeline UUID and acknowledgement timestamp. A row in `prepared` must not have a trigger timestamp or pipeline UUID. A row in `rejected` must record a bounded normalized rejection code. An `uncertain` row must remain non-retryable until reconciled.

## 3. Trigger adapter contract

Implemented as `omnis/circleci_pipeline_trigger.py` with a PostgreSQL adapter in `omnis/postgres_circleci_pipeline_dispatch.py`. PR #445 wires the adapter into the scheduler publisher; it remains disabled in deployment until its pinned CircleCI settings and secrets are provisioned.

Responsibilities:

1. Accept only a persisted `prepared` record returned by a tenant-scoped ledger operation; never accept caller-invented project, attempt, digest, or branch identity.
2. Validate the configured project slug, pipeline definition UUID, checkout/config refs, and digest formats against operator-owned configuration.
3. Persist `prepared → triggering` and commit before external HTTP I/O.
4. Make exactly one HTTPS request to CircleCI API v2:
   `POST /api/v2/project/{provider}/{organization}/{project}/pipeline/run`.
5. Supply the configured GitHub App pipeline definition and checkout/config selection.
6. Pass only non-secret pipeline parameters: canonical attempt UUID, snapshot SHA-256, and patch SHA-256.
7. Never pass an OIDC token, worker credential, private patch, source snapshot, tenant data, DSN, or secret in pipeline parameters.
8. Accept success only when the response is structurally valid and contains a canonical pipeline UUID; persist that UUID and `triggered` state.
9. Treat transport ambiguity and malformed success responses as `uncertain`; do not retry the POST.
10. Treat a definitive rejection as `rejected` with a bounded, sanitized code. Do not persist arbitrary provider response content.

The CircleCI API token belongs only in the isolated scheduler's secret environment. It must not be stored in PostgreSQL, pipeline parameters, artifacts, logs, the API process, or the worker VM. The adapter must use bounded timeouts, TLS certificate/hostname verification, a strict response-size limit, and no automatic HTTP retries.

## 4. OIDC V3 attempt authorizer

`omnis.circleci_attempt_authorizer.PostgresCircleCIAttemptAuthorizer` is implemented behind the opt-in `create_circleci_credential_exchange_router` factory. PR #450 adds the fail-closed conditional API mount, pinned CircleCI OIDC V3 provenance/JWKS, a per-attempt tenant/principal scope resolved from the immutable dispatch row after OIDC verification and dedicated transport-secret authentication, and a short-lived attempt-bound worker credential. PR #441 enforces active parent-attempt lifecycle and PR #442 adds durable one-time claim credential replay protection. The code is present as a separate ASGI service entry point, not in the general API. It remains disabled because its environment settings are absent and migration 042 is pending; it has not been verified against a live CircleCI execution.

The implementation must:

- Load the exact tenant/attempt dispatch record from PostgreSQL.
- Require state `triggered`; reject `prepared`, `triggering`, `uncertain`, `rejected`, terminal, or abandoned attempts.
- Compare the signed CircleCI project UUID with the recorded project UUID.
- Require exact configured V3 checkout source/ref and config source/ref.
- Verify workflow/job lineage against the recorded CircleCI pipeline UUID using CircleCI's authenticated read API (or another cryptographically equivalent, documented pipeline binding). The V3 identity object currently records project, workflow and job IDs plus source/ref claims; do not assume a pipeline-ID claim exists unless the token schema is independently confirmed.
- Bind the resulting short-lived credential to the exact attempt and worker identity; enforce expiry and one-time/replay protections through the existing credential mechanism.
- Fail closed when CircleCI lineage cannot be independently established, when provider API access fails, or when any claim/record differs.

The CircleCI read API credential is scheduler/control-plane-only. Never trust a pipeline UUID, workflow ID, job ID, or project UUID supplied in an unsigned request body or pipeline parameter.

## 5. Transactional reservation and duplicate suppression

The current adapter prepares a CircleCI dispatch row against an already persisted attempt. A future scheduler integration must reserve this row in the same PostgreSQL transaction that records authoritative intent to launch the validation attempt. A unique tenant/attempt constraint is the final duplicate barrier.

Because the external CircleCI call cannot participate in the PostgreSQL transaction:

- Commit the reservation before making the request.
- Commit `triggering` before network I/O.
- Make one external request only.
- Commit the returned pipeline UUID and `triggered` state after a valid acknowledgement.
- On ambiguous outcome, record `uncertain` and stop.
- Reconciliation may mark an uncertain row as triggered only after a unique exact pipeline match is established from CircleCI's authenticated API and its parameters/source/ref match the stored request fingerprint.
- Zero matches or multiple matches remain unresolved and require operator intervention.
- Never replay an uncertain reservation. A new validation attempt gets a new attempt UUID, nonce, manifest and reservation.

## 6. Pipeline workflow contract

The CircleCI workflow must remain disabled by default and retain the existing API-trigger, run-parameter, and exact free-credit acknowledgement gates.

The machine job must:

- Run as one dedicated CircleCI machine-executor job for one attempt.
- Validate the canonical attempt UUID and SHA-256 parameters as untrusted selectors, then fetch the authoritative staged artifacts from the control plane.
- Obtain `CIRCLE_OIDC_TOKEN_V3` inside the job; never pass it as a pipeline parameter or artifact.
- Exchange the OIDC token over HTTPS for a short-lived credential only after the authorizer validates the exact recorded pipeline/job.
- Fetch only the attempt's staged snapshot and patch; recompute both digests before execution.
- Produce a signed, attempt-bound result and submit it to the existing collector contract.
- Exit only after result handoff and cleanup status are durably recorded.
- Discard the CircleCI machine environment at job completion; no persistent worker host or cloud resource should be created by this integration.

No paid executor or cloud fallback is permitted. Before any real trigger, an operator must independently confirm CircleCI machine eligibility and available free credits. Until then, tests must use fake HTTP transports and must not contact CircleCI.

## 7. Least-privilege database roles

Migration 032 must not create roles. Extend the existing separately provisioned scheduler role only with the minimum columns needed to reserve and transition CircleCI dispatch rows. If the OIDC authorization endpoint is a separate process, use a separate read/authorize capability rather than giving it broad scheduler writes.

The collector, queue consumer, tenant API role, and worker must not receive CircleCI trigger-table write access. Revoke broad/default privileges before applying the allowlist. Do not grant table ownership, BYPASSRLS, schema CREATE, DELETE, or TRUNCATE.

## 8. Test and acceptance matrix

Unit tests with injected fake HTTP and clock providers:

- valid prepared row triggers exactly once and persists returned pipeline UUID;
- repeated calls cannot trigger a second pipeline for the same attempt;
- duplicate concurrent reservation loses on the unique constraint;
- invalid project slug, definition, refs, attempt UUID, or digest rejected before I/O;
- only the three approved non-secret parameters are sent;
- bearer token never appears in request body, logs, exception text, or persisted row;
- non-2xx definitive rejection is normalized and terminal;
- timeout, reset, invalid JSON, oversized body, missing/invalid pipeline UUID become uncertain and are never retried;
- persistence failure after external acceptance is treated as uncertain and is not retried;
- OIDC wrong project, workflow/job outside the recorded pipeline, wrong checkout/config source/ref, wrong attempt, non-triggered state, expired token, and replay are rejected;
- missing CircleCI lineage or unavailable read API fails closed;
- two-tenant isolation and least-privilege grants are verified in PostgreSQL 16.

Migration tests:

- migration sequence remains contiguous through 041;
- table has ENABLE and FORCE ROW LEVEL SECURITY;
- uniqueness, foreign keys, digest checks, immutable identity and state transitions are tested;
- runtime role can perform only the intended column-scoped operations;
- ordinary API and worker roles cannot read or mutate the CircleCI dispatch table.

Operational acceptance remains separate: a passing unit or migration test is not proof of a real CircleCI pipeline, machine VM, artifact transfer, signed result, or teardown. Do not enable production execution until the full evidence is attached to issue #263 and reviewed.

## 9. Explicit non-goals

This change must not trigger CircleCI, create cloud resources, enable production worker execution, install secrets, change billing, alter existing dispatch/queue semantics, or create/merge repository changes automatically. The PR is for human review only.


## 10. Implemented trigger adapter boundary

The current implementation consists of:

- `PostgresCircleCIPipelineDispatchLedger`: tenant-scoped prepare/read/transition methods for migration 032.
- `CircleCIPipelineTrigger`: operator-pinned project/definition/source/ref configuration, exact request fingerprint check, committed triggering reservation, one injected HTTPS transport call, and fail-closed triggered/rejected/uncertain persistence.
- `tests/test_circleci_pipeline_trigger.py`: fake-transport tests for success, definitive rejection, timeout ambiguity, malformed acknowledgements, pinned-config mismatch, and acknowledgement persistence failure.

The trigger adapter accepts only a persisted prepared record and the three approved non-secret parameters (attempt UUID, snapshot digest, patch digest). The API token is supplied only as an in-memory constructor secret and is used only in the Authorization header. The production transport enforces TLS verification, disables redirects, uses a bounded timeout and response body, and performs no retry.

PR #445 wires this adapter into the scheduler runtime's opt-in CircleCI publisher. No automatic or live CircleCI trigger is active in production because the feature flags, pinned project/definition/ref settings, API token, and dedicated runtime DSNs are not configured. The read-side lineage verifier and authenticated API v2 reader are implemented in `omnis/circleci_lineage.py`. PR #450 conditionally mounts the OIDC credential-exchange router with pinned V3 provenance and per-attempt tenant/principal scope resolved from the persisted dispatch row; it remains disabled until its secrets are provisioned. Fake-transport tests are not operational acceptance.


## 11. CircleCI GitHub App slug compatibility and lineage verifier

Migration 033 widens the migration-032 slug constraint for CircleCI's GitHub App project slug form (`circleci/{organization UUID}/{project UUID}`), while retaining legacy VCS slug formats. `omnis/circleci_lineage.py` verifies the exact persisted pipeline UUID, configured project slug, OIDC workflow UUID, and OIDC job UUID using CircleCI API v2 read endpoints. It bounds pagination, rejects duplicate resource IDs and repeated cursors, and fails closed on missing or mismatched lineage. The verifier accepts an injected reader; `CircleCIAPIv2Reader` supplies a production-shaped bearer-token HTTPS reader with bounded response handling. PR #450 mounts the OIDC route conditionally, but it remains disabled and has not been verified against live CircleCI. The scheduler publisher is wired by PR #445 but also remains disabled. The dedicated one-attempt machine workflow and artifact/result handoff are implemented in code but not enabled. Live-provider execution, cancellation/reaper reconciliation, and operational acceptance remain outstanding. Tests use fake readers and transports and are not live-provider or operational acceptance.
