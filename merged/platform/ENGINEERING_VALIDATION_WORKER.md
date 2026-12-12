# OMNIS isolated engineering validation worker

**Status:** protocol primitives, a constrained Docker runner, pre-execution signed-input verification, signed worker handoff, PostgreSQL dispatch ledger and durable queue, opt-in isolated scheduler runtime, immutable GitHub commit/archive intake, private attempt-scoped snapshot/patch artifact staging, scheduler/collector database authority controls, fail-closed queue lease recovery, and authenticated dispatch-claim service are implemented in code. A deployed queue consumer and remote worker transport, disposable VM provisioning, worker-key provisioning/rotation, and end-to-end production acceptance remain outstanding. The existing Docker runner is not, by itself, a production-grade VM boundary.

## Purpose and non-goals

OMNIS currently stores tenant-scoped engineering proposals and human decisions. Migrations 019–020 add append-only validation evidence, database-side digest checks, forced tenant RLS, and serialization between evidence insertion and a human decision. The proposal store explicitly does not execute code.

This document defines the trust boundary required before proposal patches or repository content are executed. It is a prerequisite for implementation, not permission to execute proposals in the API process.

The worker may produce validation evidence. After a separate human approval, a publisher may prepare a pull request. The worker must never deploy, merge, push to a protected branch, or convert a model-generated proposal into autonomous authorization.

## Non-negotiable security invariants

1. **API/worker separation.** The FastAPI process never invokes a shell, subprocess, container runtime, build tool, or model-supplied command. It has no Docker/Podman socket, worker-host SSH key, worker signing key, or validation-worker database credential.
2. **Dedicated execution boundary.** Untrusted repository content runs only on a disposable, dedicated worker VM or equivalent hardened host. A container is defense in depth inside that boundary, not the boundary itself. Never mount a host container-runtime socket into an execution container.
3. **Server-owned execution profiles.** The caller selects an allowlisted profile identifier. The platform maps it to a fixed, versioned image digest and fixed executable/argument vector. Never accept shell strings, arbitrary executable paths, image names, runtime flags, environment-variable names, or network policy from a proposal.
4. **No secrets in the sandbox.** The execution environment receives no GitHub token, database DSN, cloud credential, signing key, API token, SSH agent, host environment, or production configuration. Repository-fetch credentials, if needed, are used by a separate trusted fetcher and never mounted into the sandbox.
5. **No network by default.** The sandbox has no network connectivity or egress. Dependency acquisition occurs in a separately controlled cache-population stage using explicit allowlists and integrity-checked lockfiles. The sandbox consumes only the prepared immutable dependency snapshot.
6. **Immutable input.** The trusted intake service fetches a repository snapshot by immutable commit SHA, applies the exact proposed patch, and calculates the resulting source-tree and patch digests. Mutable branch names are descriptive metadata, never execution identity.
7. **Bounded execution.** Enforce wall-clock, CPU, memory, swap, PID, disk, inode, file-size, and output limits. Cancellation and timeout are terminal outcomes. Cleanup runs after normal completion, crashes, and worker restarts.
8. **Evidence is not approval.** A passing report is technical evidence, not a human decision. A reviewer decision binds to exact proposal and patch digests. Any change invalidates the decision and requires new validation and review.
9. **Authenticated provenance.** Worker identity is cryptographically authenticated independently of user-supplied report fields. Evidence is immutable and tenant-scoped.
10. **No autonomous deployment.** The worker cannot deploy, merge, update a protected branch, or grant itself additional permissions. Pull-request creation is a separate post-approval operation.

## Trust zones

| Zone | Component | Permitted responsibilities | Forbidden responsibilities |
| --- | --- | --- | --- |
| Control plane | OMNIS API | Validate proposal shape; create/read jobs; request validation; expose status/evidence | Execute code; hold worker credentials; access runtime socket |
| Queue/control | Dispatcher | Enqueue opaque tenant/job IDs; enforce idempotency and state | Interpret proposal text as commands; provide secrets |
| Trusted intake | Repository fetcher | Enforce repository allowlist; fetch immutable commit; verify patch; stage snapshot | Execute build scripts; expose fetch credential to sandbox |
| Execution plane | Disposable worker VM | Run fixed profile against read-only source and bounded scratch; capture results | Network egress; production access; credentials; persistent state |
| Evidence plane | Collector | Authenticate worker; validate signed result; append evidence | Trust caller-supplied tenant/actor identity |
| Approval plane | Human reviewer | Review exact diff and evidence; approve/reject exact digests | Approve a moving branch or different digest |
| PR publisher | Separate service | Create PR after approval using short-lived repository-scoped token | Push protected branches; merge; deploy |

A worker VM should be single-job and destroyed after each run. A warm pool, if introduced, must still provide a fresh VM boundary, identity, and verified teardown per job. Deleting a container alone is insufficient.

## Job lifecycle

The execution state is monotonic:

proposed → queued → running → passed | failed | blocked | cancelled | timed_out | infrastructure_error

Human approval is a separate proposal state: proposed → approved or rejected. A validation result is never approval. Evidence insertion must continue to serialize against the human decision through the parent-row lock introduced by migration 020.

1. The API validates and stores a proposal through EngineeringJobStore. It creates no process and sends no code to an execution runtime.
2. The scheduler creates a fresh attempt and nonce, registers the nonce digest in PostgreSQL, signs a manifest for the selected worker's unique identity, and atomically consumes the nonce through the scheduler-only registry adapter. It persists the signed envelope in the dispatch ledger. The provider-neutral `ValidationDispatchPublisher` commits `prepared → publishing`, sends only opaque tenant/job/attempt/worker identifiers plus the manifest digest, and records `published` only after a stable broker acknowledgement. Queue messages contain no patch, signed manifest, credentials, or commands. If dispatch outcome is uncertain, the publisher abandons that attempt and the scheduler creates a new attempt/nonce rather than replaying the signed manifest.
3. Trusted intake reloads the proposal from PostgreSQL, recomputes the canonical proposal digest, checks tenant/job state, and resolves the repository through a server-side allowlist.
4. Intake resolves the base ref to an immutable commit SHA, verifies the patch applies cleanly, stages an immutable snapshot, and calculates source-tree and patch digests.
5. The scheduler assigns a fresh, single-job worker VM and a server-selected profile. The signed manifest audience is the selected worker's unique identity, not a shared worker-pool audience. The worker receives no database DSN and no general-purpose API credential.
6. The worker verifies the scheduler signature and audience offline, checks the exact local profile, runs the fixed Docker profile, compares the staged source and patch digests, and signs the structured result. The scheduler consumes the durable nonce before queue publication. The worker has no PostgreSQL DSN, nonce callback, or network dependency and does not write directly to PostgreSQL. The current adapter is `omnis.signed_validation_worker.SignedValidationWorker`.
7. The evidence collector authenticates the worker, validates manifest/result binding, recomputes digests, confirms the job remains eligible, and inserts evidence using the dedicated database role and transaction-local tenant/principal context.
8. The worker VM and scratch artifacts are destroyed. Evidence retains profile/image identity, result metadata, digests, and bounded logs or log digests under a defined retention policy.
9. A human reviewer inspects the exact source commit, patch digest, profile, image digest, result, and report. Approval binds to the proposal and patch digests.
10. Only after approval may the separate publisher create a pull request. It rechecks approved digests and uses a short-lived GitHub App installation token scoped to the one repository and required PR permissions.

## Sandbox hardening baseline

The VM boundary must be provisioned and attested independently of proposal content. Inside it, each job should use all applicable controls:

- Dedicated non-root UID/GID, no supplementary groups.
- Read-only root filesystem and source mount; separate size-limited scratch is the only writable path.
- Drop all Linux capabilities; enable no-new-privileges; apply restrictive seccomp and AppArmor/SELinux policy.
- Disable network interfaces and egress. DNS blocking or proxy variables alone are not network isolation.
- Apply cgroup v2 CPU, memory, swap, PID, and I/O limits; enforce an external wall-clock watchdog.
- Apply filesystem quota and inode limits; reject device nodes, setuid/setgid files, path traversal, and symlinks escaping the staged snapshot.
- Use a minimal fixed environment, working directory, locale, and timezone. Never inherit host environment variables.
- Use an immutable image digest signed by the platform build pipeline. Record image digest, SBOM digest, and profile version.
- Limit stdout/stderr bytes, line length, artifact count, and artifact size. Redact defensively even though secrets must not be present.
- Terminate the entire cgroup/process tree on timeout or cancellation, not just the immediate child.
- Destroy VM and ephemeral storage after result handoff. Verify teardown; quarantine the host if cleanup cannot be confirmed.

A container on the API host, a subprocess with a timeout, or a container with a mounted runtime socket does not satisfy this baseline.

## Execution profile contract

Profiles are platform-owned, reviewed, and versioned. Each profile defines a stable ID/version, immutable runtime image digest, fixed executable and argument array, supported project/runtime detection rules, fixed environment allowlist, working directory, dependency snapshot policy, lockfile requirements, resource ceilings, timeout, output limits, report schema, owner, review date, and retirement status.

Reject unknown profiles. Do not install dependencies dynamically during untrusted execution. Do not infer commands from README files, package scripts, Makefiles, workflow YAML, agent plans, or model-generated text unless the selected profile explicitly runs that file as part of its documented test behavior. Such scripts remain untrusted and execute only inside the disposable VM.

## Signed manifest and evidence envelope

The trusted scheduler signs a canonical manifest containing:

- schema version, unique attempt ID, tenant ID, engineering job ID;
- proposal SHA-256 and patch SHA-256;
- repository identity, immutable base commit SHA, and staged source-tree digest;
- profile ID/version, immutable image digest, and fixed command-vector digest;
- dependency snapshot and SBOM digests where applicable;
- resource ceilings, start/deadline, worker audience, expiry, and one-time nonce.

The worker signs a canonical result envelope bound to the manifest digest. It includes worker identity/key ID, timestamps, terminal status, exit code or normalized termination reason, profile/image/command digests, bounded stdout/stderr digests, test summaries, artifact digests, and teardown result.

The evidence collector independently verifies scheduler and worker signatures, key status, nonce/expiry, tenant/job binding, profile allowlist, timestamps, output limits, and digest consistency. It calculates the patch digest from staged bytes and the report digest from the canonical persisted representation. Caller-computed hashes are not proof.

**Current schema limitation:** migration 019 stores proposal and patch digests, status, runner ID/version, actor ID, timestamps, JSON report, and a database-checked report digest. It does not itself provide a cryptographic worker-signature column or prove that runner_id is an authenticated worker. The first implementation must add a reviewed schema change for signed provenance or store a verifiable signed envelope inside the immutable report with strict schema validation. The existing report hash must never be described as a worker signature.

## Database and credential boundaries

- Keep the OMNIS API role separate from the validation worker/evidence collector. The API role must not receive INSERT on the validation table.
- Do not put the worker role DSN in the API environment or sandbox. Prefer a small collector service that alone can reach PostgreSQL.
- The collector role may read only required job, tenant, principal, and active-membership rows and insert validation rows. It must not UPDATE, DELETE, TRUNCATE, own schema objects, create schema objects, or bypass RLS.
- Bind tenant and principal context transaction-locally. The principal must be an active, authorized worker identity for that tenant/job; never accept actor identity from the report body.
- The worker has no database network access. Only the evidence collector connects to PostgreSQL.
- Use a distinct short-lived queue capability per attempt. Enforce audience, expiry, nonce, and one-time consumption to prevent replay.
- The PR publisher uses a separate GitHub App installation token scoped to one repository and minimum PR permissions. Never place it in the worker or collector.

## Failure handling and observability

Normalize outcomes without losing forensic detail: passed, failed, blocked, cancelled, timed_out, and infrastructure_error. A failed test is not an infrastructure failure. Missing signatures, stale nonce, digest mismatch, policy violation, or cleanup failure is never passed.

Use idempotent attempt IDs and reject duplicate result submission. Retries create new attempt IDs and preserve earlier immutable evidence. Do not overwrite earlier reports. Operational logs may include tenant/job/attempt IDs, profile/image digests, timestamps, normalized outcome, and correlation IDs; never log secrets or unbounded source contents.

If VM teardown cannot be confirmed, quarantine the host and block new jobs on it. If evidence insertion fails, retain the signed envelope in a restricted bounded retry queue. Do not report evidence as durable until the database transaction commits.

## Required acceptance tests

Before enabling execution for any tenant, demonstrate:

1. API request handling cannot spawn a process and has no runtime socket or worker secret mounted.
2. Outbound TCP, DNS, UDP, IPv6, loopback-to-host, metadata-service, and Unix-socket access from an untrusted test all fail.
3. Reads of host paths, environment secrets, other tenants' snapshots, and prior-job scratch all fail.
4. CPU, memory, PID, disk, inode, output, and wall-clock exhaustion terminate the entire job with a non-passing outcome.
5. Cancellation, worker crash, host reboot, and collector outage leave no reusable sandbox state and no false success.
6. Any changed base commit, patch, profile, image, command vector, dependency snapshot, or manifest invalidates prior evidence and approval.
7. Forged worker ID, invalid/revoked signature, expired manifest, replayed nonce, mismatched tenant/job, malformed report, and digest mismatch are rejected.
8. Evidence remains tenant-isolated and append-only, and serializes against approval/rejection under migration 020.
9. API role cannot insert evidence; worker cannot access PostgreSQL; collector cannot mutate evidence.
10. PR publisher cannot push protected branches, merge, deploy, or act on an unapproved repository.
11. Teardown is verified; teardown failure quarantines the host and cannot yield passed.
12. An end-to-end run produces independently verifiable provenance from proposal through signed result, immutable evidence, human approval, and PR creation.

No production tenant should be enabled until the threat model, runbook, key rotation/revocation procedure, retention policy, and acceptance evidence have been reviewed.

## Implementation sequence

1. Approve the trust model, worker identity, report schema, and profile registry.
2. Implement canonical signed manifests/results, key rotation/revocation, nonce replay protection, and verifier tests without executing code.
3. Implement the separate evidence collector and least-privilege DB role; prove API-role denial and tenant binding.
4. Provision the disposable VM boundary, resource enforcement, cancellation, teardown verification, and audit trail.
5. Support one narrowly defined runtime through one immutable profile; do not support arbitrary commands.
6. Expose evidence and exact digests in human review; invalidate stale approvals.
7. Add post-approval PR creation only, with repository-scoped short-lived credentials and protected-branch denial tests.
8. Test in a non-production tenant, complete isolation acceptance, then enable tenants deliberately.

Until these steps are complete, OMNIS must continue to treat validation as externally supplied evidence and must not execute repository patches.


## Implemented signed worker handoff

`SignedValidationWorker` is the protocol adapter between the existing
`DockerValidationRunner` and the evidence collector. The scheduler consumes
the durable nonce before dispatch through `verify_manifest` and
`PostgresValidationNonceRegistry`. The worker verifies the signed manifest
offline through `verify_manifest_signature`; it does not consume the nonce or
make a network call. It refuses to start unless the audience equals its unique
worker identity and the local policy ID, image digest, profile version, and
fixed command-vector digest match the signed profile.

The command-vector digest is SHA-256 over the protocol canonical JSON encoding
of the ordered argument vectors:

```python
sha256(canonical_json([list(argv) for argv in policy.commands])).hexdigest()
```

Before Docker creates or starts a container, the worker verifies the exact
patch digest against the signed manifest. The runner copies the repository into
a private normalized workspace, computes its source-tree digest, and compares it
to the signed manifest before image inspection or container creation. A mismatch
aborts before proposal code executes. After execution, the worker compares the
runner's base-snapshot and patch digests again to the manifest. It signs the
result envelope with its dedicated Ed25519 worker key. A runner cleanup failure raises an error and cannot produce
a passing signed result. The runner captures Docker CLI stdout and stderr through separate pipes while
applying one combined byte ceiling. The worker signs the independently captured
stream digests in `stdout_sha256` and `stderr_sha256`; raw output is not included
in the signed result.

The worker has no nonce callback, database credential, or network dependency.
The scheduler alone uses its dedicated nonce-registry DSN to register and
consume attempts before queue publication. A production deployment still needs an authenticated queue consumer and remote
worker transport, disposable VM provisioning, worker-key provisioning/rotation,
and end-to-end acceptance tests. The queue consumer must fetch the attempt-scoped
artifact from the private shared volume, transfer it to the authenticated worker,
renew the lease during execution, and acknowledge only after signed result
collection. A queue
redelivery must never replay a claimed attempt: expired claimed work is
terminalized, and any retry requires a new attempt and nonce. The runtime and
adapter tests do not claim that production dispatch or VM isolation has been
deployed.


The collector's trusted worker registry maps each Ed25519 key ID to one worker
identity. Configure `expected_audience` as the same key-ID-to-worker-ID mapping;
the verifier requires the signed manifest audience, trusted key identity, and
result worker ID to agree. A shared pool audience is not accepted for this
worker-targeted dispatch mode.


## Scheduler manifest issuer

`omnis.signed_validation_scheduler.ValidationDispatchIssuer` is the scheduler
preparation primitive. It accepts only operator-configured repository, worker,
and profile registries; creates a fresh attempt ID and high-entropy nonce;
signs the worker-targeted manifest; registers the nonce digest; and calls
`verify_manifest` with the nonce-registry consumer. It returns the manifest
only after durable consumption succeeds. Queue publication is intentionally a
separate caller action and must happen only after `issue` returns. If queue
publication is uncertain, the scheduler must abandon that attempt and issue a
new one rather than replaying the manifest.

This issuer does not fetch repositories, resolve mutable refs, stage source
trees, update job lifecycle state, or publish queue messages. Those remain
separate scheduler/intake responsibilities.

## Isolated scheduler runtime

`omnis.validation_scheduler_runtime.build_validation_scheduler_service_from_env`
constructs the complete trusted proposal-to-artifact scheduler only when
`OMNIS_VALIDATION_SCHEDULER_ENABLED=true` and every required setting is
present. It wires the signed manifest issuer, PostgreSQL nonce registry,
dispatch ledger, tenant-scoped PostgreSQL queue publisher, and dispatch
orchestrator. The scheduler DSN must authenticate as the non-owner
`omnis_validation_scheduler` role. The service principal is configured
out-of-band and must have active membership in each tenant it dispatches for.

The scheduler configuration is deliberately separate from the FastAPI/API
environment and the worker VM. It requires a canonical base64url Ed25519 seed,
an exact server-owned profile registry, an explicit repository allowlist, and
a key-ID-to-worker identity map. The runtime exposes no HTTP route and does not
start code execution. Its queue reaper uses the same tenant-scoped scheduler
role to fail closed on expired claimed-worker leases.
Core settings are `OMNIS_VALIDATION_SCHEDULER_ENABLED`,
`OMNIS_VALIDATION_SCHEDULER_DATABASE_URL`,
`OMNIS_VALIDATION_SCHEDULER_PRINCIPAL_ID`,
`OMNIS_VALIDATION_SCHEDULER_PRIVATE_KEY_B64`,
`OMNIS_VALIDATION_SCHEDULER_ALLOWED_PROFILES_JSON`,
`OMNIS_VALIDATION_SCHEDULER_ALLOWED_REPOSITORIES_JSON`, and
`OMNIS_VALIDATION_SCHEDULER_WORKER_IDS_JSON`. The complete service also requires
`OMNIS_VALIDATION_ARTIFACT_ROOT`; `OMNIS_VALIDATION_GITHUB_TOKEN` is optional for
public repositories and should be a short-lived GitHub App installation token
for private repositories. Construct the service with
`build_validation_scheduler_service_from_env()` in a separate trusted process;
a missing flag or partial configuration fails closed. The artifact root must be
a private shared volume mounted by the scheduler and queue consumer, never by
the worker. The consumer retrieves artifacts by attempt ID and transfers them
over the authenticated worker channel.

The low-level signed issuer remains independent of repository access. The
complete scheduler service composes it with the immutable intake implementation:
it loads the current proposed job from PostgreSQL, resolves the persisted base
ref to a full GitHub commit SHA, downloads the exact commit archive without
forwarding credentials across redirects, rejects unsafe tar entries, computes
the worker-identical normalized source-tree digest, and stores the snapshot and
patch under the reserved attempt UUID. The manifest is issued only after the
private artifact copy is verified. Never populate repository, patch, or digest
fields from request data, mutable branch names, or an LLM-generated claim. The
deployed queue consumer and authenticated worker transport remain outstanding.


## Durable dispatch ledger (migration 023)

Migration 023 adds `omnis.tenant_validation_dispatch`, a tenant-scoped record of the signed manifest and its one-time dispatch lifecycle. The attempt ID, worker identity, manifest digest, signed manifest, and creation timestamp are immutable. State changes are monotonic: `prepared` → `publishing` → `published` → `running` → one terminal result, or `abandoned` from any nonterminal stage.

The publisher must commit `prepared` → `publishing` before contacting the broker. Only a confirmed broker acknowledgement permits `publishing` → `published`, with the broker message ID. A crash or ambiguous broker response leaves the attempt in `publishing`; it must be explicitly abandoned and replaced with a fresh attempt and nonce. Never automatically retry or republish a `publishing` or `published` attempt. This deliberately chooses at-most-once dispatch over transparent retry because the worker currently verifies manifests offline and cannot independently consult a replay registry.

The migration creates storage and RLS policies only. It does not grant runtime privileges, implement a broker adapter, or enable execution. Provision a dedicated scheduler principal/role with only the minimum required table permissions after reviewing the deployment role model. The signed manifest contains a short-lived nonce; protect the table and its backups as dispatch-sensitive data. Do not expose this table through tenant-facing APIs.


The dispatch ledger does not create or grant a production database role. Keep `omnis_validation_scheduler` separate from `omnis_app`; grant the scheduler only the required `SELECT`, `INSERT`, and `UPDATE` privileges on `omnis.tenant_validation_dispatch`, and keep the table out of tenant-facing API responses. Do not grant these privileges to the worker VM or general application role. Apply RLS tenant/principal context transaction-locally for each scheduler operation.


## PostgreSQL dispatch adapter and result collection

`omnis.postgres_validation_dispatch.PostgresValidationDispatchLedger` persists the issuer's signed envelope and provides explicit `prepare`, `begin_publish`, `mark_published`, `mark_running`, `complete`, and `abandon` operations. It does not call a broker. The scheduler must call `begin_publish` and commit before the broker request; it may call `mark_published` only after receiving a broker acknowledgement with a stable message ID. A timeout or uncertain outcome is not a retry signal: call `abandon` and issue a new attempt with a new nonce.

The evidence collector now locks and checks the matching dispatch row before accepting a worker result. Tenant, job, worker identity, and canonical signed-manifest digest must match, and the dispatch must be in `running`. In the same database transaction as the immutable validation evidence and audit event, the collector moves the dispatch to the verified terminal result state. Results for abandoned, unpublished, or otherwise non-running attempts are rejected. Repeated identical result collection is idempotent only when the stored evidence and terminal dispatch state agree.

The scheduler and collector require separate narrowly scoped database roles. The scheduler needs the migration-specific SELECT/INSERT/UPDATE privileges for dispatch preparation and transitions. The collector needs SELECT/UPDATE on the dispatch ledger in addition to its existing validation-evidence and audit privileges. Neither role should be a table owner or superuser; the worker VM receives no database credential. Apply tenant and principal settings transaction-locally on every operation.


Migration 024 also protects the dispatch insert itself: the database checks the signed envelope's tenant/job/attempt/worker binding, the current proposal digest, the exact proposed patch digest, and that the engineering job is still `proposed`, while holding a parent-row share lock against a concurrent human decision. This is a database guard in addition to the scheduler's allowlists and cryptographic signature verification; it does not make PostgreSQL a signature verifier.


The scheduler adapter's `complete` method is restricted to operational terminal states (`cancelled`, `timed_out`, and `infrastructure_error`) and requires a bounded failure code. It cannot mark an attempt `passed`, `failed`, or `blocked`; those validation-result states are reserved for the signed evidence collector, which verifies the worker envelope and commits the result with the evidence/audit transaction. This is an application-layer boundary; production database grants and role separation must continue to prevent the scheduler role from bypassing the adapter with arbitrary SQL.


## Opaque queue publisher contract

`omnis.validation_dispatch_publisher.ValidationDispatchPublisher` is the provider-neutral control-plane boundary between the PostgreSQL dispatch ledger and a durable queue. It accepts a prepared dispatch record and an injected queue adapter implementing `publish(message, idempotency_key=...)`. The adapter must return a stable, non-empty broker message ID only after durable acceptance.

The message schema is `omnis-validation-dispatch-v1` and contains only `tenant_id`, `job_id`, `attempt_id`, `worker_id`, and `manifest_sha256`. The shared `parse_validation_dispatch_message` parser rejects missing or additional fields, unsupported schema versions, malformed UUIDs, invalid worker IDs, and non-canonical digests; it returns a frozen typed envelope. The attempt ID is the broker idempotency key. The signed manifest, nonce, patch, source snapshot, commands, credentials, and environment are never placed in the queue message. A consumer must resolve the signed manifest through a separately authenticated control-plane handoff; that retrieval service is not implemented yet.

The publisher commits `prepared → publishing` before broker I/O. It marks the attempt `published` only after receiving a stable acknowledgement. A timeout, malformed acknowledgement, or failure to persist the acknowledgement is treated as uncertain delivery: the attempt is abandoned where possible and must never be republished. If abandonment cannot be persisted, the row remains in `publishing` for operator reconciliation; do not retry it. This intentionally favors at-most-once dispatch over silent duplicate execution.

The current publisher is not a production broker integration. No Redis, SQS, RabbitMQ, or cloud queue SDK is bundled or selected by this core contract. A production adapter must document its durability/ack semantics, enforce the idempotency key, use TLS and workload identity, bound message size and retries, and expose a stable message ID. It must not add payload fields outside the allowlisted schema.


## Opaque dispatch claim and manifest retrieval

`ValidationDispatchClaimService` accepts the exact opaque queue envelope and an independently authenticated worker identity supplied by a trusted transport adapter. It rejects a worker whose authenticated identity does not equal the message's worker audience, and it does not accept a manifest or execution instructions from the queue.

`PostgresValidationDispatchLedger.claim_for_worker` performs one atomic `published → running` update constrained by tenant, job, attempt, worker identity, and manifest digest. The same statement returns the persisted signed manifest. Before the transaction commits, the adapter recomputes the canonical manifest digest and checks every identity field against the dispatch row and queue envelope; any mismatch raises and rolls the state transition back. A duplicate delivery cannot claim a row already in `running` state.

The control-plane principal is configured server-side. The worker does not receive a PostgreSQL DSN or database principal. The `authenticated_worker_id` argument is a trust boundary: a future HTTP/gRPC adapter MUST derive it from verified workload credentials (for example, a per-worker mTLS certificate mapped to a provisioned worker identity), MUST NOT copy it from a request body or queue field, and MUST authenticate before calling this service.

**Transport limitation:** this change provides the claim/retrieval core and its service contract only. It does not implement an HTTP/gRPC endpoint, mTLS certificate issuance/rotation, worker registry, provider-specific queue consumer, or remote result transport. Until those adapters exist and are tested, this is not a remotely reachable worker-control plane and must not be described as production worker connectivity.


## Authenticated worker credential transport

`validation_worker_credentials.py` defines short-lived Ed25519-signed worker bearer credentials and a FastAPI router factory for `POST /internal/validation/dispatch/claim`. Credentials are limited to five minutes, carry a fixed claim-endpoint audience, a canonical token UUID, issue/expiry timestamps, and a provisioned worker identity. Verification requires both an out-of-band trusted public-key ring and an explicit signing-key-ID-to-worker-ID mapping; a valid signature from a key provisioned for a different worker is rejected. The endpoint authenticates the bearer credential before parsing or claiming the queue envelope and returns generic errors rather than database details.

The router factory is deliberately dependency-injected. The host API must include it with a configured `ValidationDispatchClaimService` and `WorkerCredentialVerifier`, provision signing keys and worker mappings out of band, and expose it only over HTTPS. It now also refuses to start without a durable `PostgresWorkerCredentialReplayGuard`; migration 038 stores the signed credential's random token UUID and expiry and atomically permits one claim only. Grant that narrow function capability to the isolated `omnis_validation_scheduler` role, never `omnis_app` or the worker. Apply migration 038 before enabling the claim route. The queue payload remains opaque; its worker ID is only a consistency check against the independently authenticated credential. The existing atomic ledger claim remains the single-use gate.

**Integration status:** the credential protocol and FastAPI router factory are implemented, but the router is not yet mounted into the production OMNIS app. Credential issuance/provisioning, rotation/revocation operations, HTTPS ingress configuration, rate limiting, and an end-to-end remote worker test remain outstanding. Do not treat this change as a deployed worker endpoint until those pieces are configured and verified.

### Opt-in OMNIS API mount

The OMNIS gateway can now mount the claim router at
`POST /v1/internal/validation/dispatch/claim`, but it remains disabled unless
`OMNIS_VALIDATION_WORKER_CLAIM_ENABLED=true` is explicitly set. Enabling it
requires all of the following settings:

- `OMNIS_VALIDATION_WORKER_HTTPS_TERMINATION_CONFIRMED=true`: operator
  confirmation that a trusted ingress terminates TLS and forwards to the ASGI
  application over a trusted channel. The route independently rejects requests
  whose ASGI URL scheme is not HTTPS.
- `OMNIS_VALIDATION_DISPATCH_DATABASE_URL`: a dedicated PostgreSQL DSN for
  the dispatch control plane. It never falls back to `OMNIS_DATABASE_URL`.
- `OMNIS_VALIDATION_DISPATCH_PRINCIPAL_ID`: the provisioned canonical UUID
  used by the claim service and database RLS policy.
- `OMNIS_VALIDATION_WORKER_PUBLIC_KEYS_JSON`: non-empty JSON object mapping
  signing key IDs to base64url-encoded raw 32-byte Ed25519 public keys.
- `OMNIS_VALIDATION_WORKER_IDS_JSON`: non-empty JSON object mapping the same
  key IDs to provisioned worker identities. The key sets must match exactly.

A partial or malformed enabled configuration prevents application startup;
there is no fallback to the general application database role. Private keys
must never be placed in these settings. The endpoint accepts only `application/json` and caps the queue envelope at
4 KiB before parsing. The endpoint is audited by the existing `/v1/`
request-audit middleware. The HTTPS confirmation is an operator
assertion, not automatic proof of ingress configuration; deployment review
must verify TLS termination, trusted proxy handling, network isolation,
rate-limiting, key rotation/revocation, and the dedicated database role's
least-privilege grants before enabling remote workers.

The mount is an integration point, not evidence that a broker consumer,
worker fleet, immutable repository intake, disposable VM isolation, or
end-to-end result transport has been deployed.



## Authenticated worker result submission

The OMNIS API now has a separate opt-in result ingress at
`POST /v1/internal/validation/results`. It uses the
`omnis-validation-result-submit` bearer-credential audience, which is
distinct from the dispatch-claim audience. A claim credential therefore
cannot be replayed against the result endpoint. Credential keys are
provisioned separately from worker result-signing keys.

The endpoint authenticates the bearer credential before reading the body,
requires HTTPS and `application/json`, rejects duplicate JSON keys, and
caps the request at 512 KiB. The authenticated worker identity must match
the signed result payload. The collector then verifies the scheduler manifest
signature, worker result signature, worker-key identity, execution profile,
audience, attempt, manifest digest, and signed execution time window. It
also locks the durable dispatch row and requires the exact tenant, job,
attempt, worker and manifest digest in `running` state.

The collector commits the immutable signed evidence report, audit event and
dispatch terminal transition in one PostgreSQL transaction. Identical
re-submission is idempotent only when the stored report and terminal state
match. The route does not accept a caller-selected validation status.

### Fail-closed result ingress configuration

Result ingress is disabled unless
`OMNIS_VALIDATION_RESULT_SUBMIT_ENABLED=true`. Enabling it requires all
of the following settings:

- `OMNIS_VALIDATION_RESULT_SUBMIT_HTTPS_TERMINATION_CONFIRMED=true`
- `OMNIS_VALIDATION_RESULT_DATABASE_URL`: dedicated PostgreSQL collector DSN
- `OMNIS_VALIDATION_RESULT_COLLECTOR_PRINCIPAL_ID`: canonical provisioned UUID
- `OMNIS_VALIDATION_RESULT_CREDENTIAL_PUBLIC_KEYS_JSON`: Ed25519 public
  keys for short-lived result-submit bearer credentials
- `OMNIS_VALIDATION_RESULT_CREDENTIAL_WORKER_IDS_JSON`: matching key-ID to
  worker-ID map for those bearer credentials
- `OMNIS_VALIDATION_RESULT_WORKER_PUBLIC_KEYS_JSON`: worker result-signing
  public keys
- `OMNIS_VALIDATION_RESULT_SCHEDULER_PUBLIC_KEYS_JSON`: scheduler manifest
  public keys
- `OMNIS_VALIDATION_RESULT_WORKER_IDS_JSON`: matching result-signing
  key-ID to worker-ID map
- `OMNIS_VALIDATION_RESULT_ALLOWED_PROFILES_JSON`: server-owned profile
  registry containing exactly `profile_version`, `image_digest`, and
  `command_sha256` for each profile

The credential keyring and result-signing keyring are deliberately separate.
Private keys must never be placed in API environment settings. The collector
and audit adapter use the same dedicated database DSN so their writes share
the caller-owned transaction. Provision the collector role with only the
minimum SELECT/INSERT/UPDATE privileges required by migrations 019 and
023–025, the audit append privileges, and the required RLS policies. It must
not be a table owner or superuser; the worker receives no database credential.

This is an implemented API integration point, not a deployed worker fleet.
Credential issuance/distribution, key rotation/revocation, ingress TLS and
network controls, production database grants, queue consumer delivery,
disposable VM execution, and an end-to-end remote worker acceptance test
remain deployment gates. The HTTPS environment
flag is an operator assertion, not proof of the ingress topology.


## PostgreSQL-backed durable dispatch queue

Migration 026 and `omnis.postgres_validation_queue.PostgresValidationQueue`
provide a first-party PostgreSQL broker adapter. It stores only the exact
six-field opaque dispatch message, enforces tenant RLS, binds each message to
the dispatch ledger, and provides idempotent enqueue plus leased, concurrent
`SKIP LOCKED` delivery. Queue rows become eligible only after the corresponding
dispatch ledger transition reaches `published`; an abandoned or uncertain
attempt is therefore not delivered to a worker. Lease tokens bind acknowledgement
and release to the current consumer, and expired leases support redelivery.

The adapter's receive/renew/acknowledge/release methods are library operations;
a separately deployed consumer still needs to poll under a dedicated tenant
service principal and deliver messages over the authenticated worker transport.
The lease must be renewed throughout execution and acknowledged only after the
signed result collector commits a terminal state. Acknowledging immediately
after claim would leave a later worker crash unrecoverable. Release is allowed
only before sending a claim or after a definitive no-claim response; on timeout
or an ambiguous transport result, never release the lease. The scheduler-only
reap_expired_leases operation handles the crash window fail-closed: after the
lease expires, it atomically marks a still-running dispatch infrastructure_error
and acknowledges the queue row. It never resets a claimed attempt to published
or automatically re-executes untrusted code. A retry must create a fresh attempt
and nonce. If a signed result was already committed, the reaper only acknowledges
the queue row. This closes the ambiguous-claim recovery gap at the state-machine
level, but does not substitute for an end-to-end worker/queue acceptance test or
a deployed consumer. Workers receive neither the queue DSN nor direct database
access.


## Human approval gate (migration 027)

At least one validation attempt must be `passed` and bind to the exact current
proposal and patch digests, and no dispatch may remain active, before a proposed
job can transition to `approved`.
The application decision path checks this before updating the job, and the
database trigger independently enforces it for direct SQL updates. Migration
020's parent-row lock serializes evidence insertion with the approval update:
if evidence commits first, approval can proceed once all dispatches are terminal;
if approval starts first without passed evidence or while a dispatch is active, it
fails and the evidence/dispatch transaction can proceed afterward.
Rejection remains available without validation evidence. The application role
therefore needs tenant-scoped `SELECT` on
`omnis.tenant_engineering_validation`, but no evidence INSERT privilege.


## Queue consumer and operational runtime

The provider-neutral consumer orchestration is implemented in
`omnis.validation_queue_consumer.ValidationQueueConsumer`. It leases only
opaque queue messages, mints attempt-bound claim credentials, claims through
the HTTPS control plane, resolves the attempt artifact from the private shared
artifact store, verifies source and patch digests, delegates manifest/profile
verification and execution to `SignedValidationWorker`, submits the signed
result over HTTPS, and acknowledges only after the collector returns a durable
success response. Ambiguous claim or result transport outcomes are never
released or acknowledged; the lease and scheduler reaper own recovery.

`omnis.validation_worker_https.WorkerHTTPSControlPlaneClient` enforces HTTPS
URLs and uses the platform's default TLS certificate/hostname verification.
`omnis.validation_worker_consumer_runtime` provides a fail-closed process
builder and module entry point. It requires a dedicated PostgreSQL
`omnis_validation_queue_consumer` role, a tenant/principal scope, attempt-bound
credential keys, a worker result-signing key mapped to the worker identity,
scheduler public keys, a private artifact root, and fixed operator-owned
profiles. It is disabled unless
`OMNIS_VALIDATION_CONSUMER_ENABLED=true`.

The consumer currently runs on a dedicated worker host and reads artifacts
from the private scheduler/consumer shared volume. The volume is permissioned
and content-verified; it is not a remote authenticated artifact-transfer
protocol. If scheduler and worker are separated onto different hosts, implement
and test an authenticated attempt-scoped artifact endpoint or equivalent
mTLS transfer before deployment. Do not expose the volume over an unauthenticated
file server.

The consumer health snapshot reports liveness, readiness, last poll/success,
consecutive errors, processed/acknowledged/uncertain counts. This is an
in-process snapshot only; deployment still needs a service supervisor and
metrics/log export.

## Per-attempt VM lifecycle guard

`omnis.validation_vm_lifecycle.DisposableAttemptVMLifecycle` defines the
provider contract for one fresh VM per attempt: create with a provider-enforced
TTL, wait for readiness, execute, destroy, independently query resource
existence, and append lifecycle evidence. Teardown failure or evidence-sink
failure is a hard acceptance failure. The module is provider-neutral; no
AWS/Azure/GCP/DigitalOcean/CircleCI resource adapter is configured or deployed
by this repository change. It must not be treated as proof of per-attempt VM
isolation until a concrete provider adapter and remote worker execution path
are wired in and exercised.

See `OMNIS_VALIDATION_WORKER_OPERATIONS.md` for least-privilege SQL grants,
runtime configuration, network controls, recovery semantics, health signals,
and the required production acceptance packet.

## Docker sandbox teardown verification

The CircleCI machine acceptance probe does not treat a failed `docker inspect` as proof that a container is absent. After requesting removal, it performs an independent `docker ps -a --no-trunc` query filtered by the exact container ID. Only a successful query with no matching container is recorded as `verified_removed`. A still-present container is recorded as `failed`; a query error is recorded as `verification_unavailable` and fails acceptance. The query's stdout and stderr are retained in the job artifact directory.

This verifies the Docker sandbox only. It does not establish a concrete cloud VM provider lifecycle, remote worker execution, or production worker acceptance; those remain separate gates under issue #263.

The fake-Docker regression fixture models container presence: `create` marks the exact container ID present, successful `rm -f` removes it, and failed or omitted removal leaves it visible to `ps`. The fake emits an empty result only for the exact `-a --no-trunc --filter id=<container-id> --format {{.ID}}` query. The test also asserts that both the removal request and exact-ID verification command were issued, preventing a permissive stub from producing a false pass.


## CircleCI machine evidence provenance

Before the machine acceptance artifact packet is stored, the CircleCI job runs
`scripts/ci/validate_omnis_worker_vm_evidence.py`. It requires the machine
executor record and container evidence to identify the same CircleCI build URL,
workflow ID, job name, build number, and commit SHA. It also binds the container
record to the same outer VM hostname, boot ID, and kernel. The expected job name
is fixed to `omnis-worker-vm-acceptance`.

The validator fails closed unless the machine-executor marker is exactly
`true`, the container teardown is `verified_removed`, the evidence exit code
is the integer `0` (not a boolean or string), and the probe contains exactly the
four required isolation assertions with every value exactly `true`.

Before comparing the records, it also validates CircleCI identity syntax: the
workflow, organization, and project identifiers must be canonical UUIDs; the
build number must be a positive decimal string; the commit must be a 40-character
hexadecimal SHA; and the build URL must be an HTTPS
`app.circleci.com/jobs/circleci/{organization}/{project}/{build-number}` URL
whose build number matches the recorded value. These checks reject malformed
or internally inconsistent identifiers, but they do not cryptographically
authenticate an artifact or replace the separate worker-signature protocol.

The container record must also identify the exact acceptance container: its
name must include the recorded CircleCI build number, its Docker ID must be a
64-character lowercase hexadecimal value, and its image reference must be the
digest-pinned `python@sha256:<digest>` form. Missing container identity or a
mutable image tag is rejected before the packet can be accepted.

This is an artifact-provenance consistency check for the CircleCI machine/Docker
smoke test. It does not establish a disposable cloud VM per validation attempt,
a deployed remote worker, authenticated cross-host transfer, or production
worker acceptance; those remain separate gates under issue #263.

## Machine acceptance preflight failure evidence

The Docker machine-acceptance script installs its `EXIT` cleanup/evidence trap
before checking the Docker CLI, daemon, or pulling the pinned probe image.
Failures in those preflight stages therefore produce
`worker-vm-isolation-evidence.json` with a non-zero exit code and
`container_not_created` teardown state. This is diagnostic evidence only;
it must never be interpreted as a successful isolation run.

The artifact directory must be creatable and Python 3 must be available before
the trap can write the JSON record. CircleCI cancellation or hard job timeout
can still prevent ordinary post-step artifact storage, so those cases require
separate always-run cleanup/retention handling.

Focused regression command:

```bash
PYTHONPATH=merged/platform python -m pytest -q merged/platform/tests/test_omnis_worker_vm_acceptance_script.py
```



## Independent Docker inspect artifact validation

The machine acceptance packet includes `container-inspect.json`, captured from
the exact container ID returned by `docker create`. The evidence validator
requires exactly one inspect record and binds its Docker ID, container name,
and configured image to the worker evidence. It independently checks the
recorded HostConfig for `--network none`, a read-only root filesystem,
capability drop with no added capabilities, `no-new-privileges`, non-privileged
mode, bounded PID/memory/swap/CPU limits, and the restricted `/tmp` tmpfs
options. Missing, ambiguous, mismatched, or weakened inspect records fail closed.

This validates the preserved Docker configuration record in addition to the
in-container probe assertions. It is still not a cryptographic signature over
the artifact packet and does not prove a disposable cloud VM or deployed worker
lifecycle. The focused validator suite is
`PYTHONPATH=merged/platform python -m pytest -q merged/platform/tests/test_omnis_worker_vm_evidence.py`.


## CircleCI machine-acceptance evidence retention on cancellation and timeout

The first machine-acceptance run step registers a CircleCI `teardown` block before
the Docker probe and machine-identity steps. The teardown validates whatever
evidence exists, writes `evidence-validation.log` and
`evidence-validation-status.txt`, and then attempts to store the complete
`/tmp/omnis-worker-acceptance` directory as a CircleCI artifact. The artifact
store is part of the teardown rather than an ordinary trailing job step, so it
is attempted after success, failure, cancellation, and job runtime timeout.
An invalid or incomplete evidence packet remains a failed acceptance; artifact
retention does not turn partial evidence into a pass.

Docker CLI and daemon checks are deliberately left to
`omnis_worker_vm_acceptance.sh`, after that script installs its EXIT evidence
trap. The earlier CI preflight only creates the artifact directory and checks
shell syntax, so it cannot short-circuit the script's Docker failure recording.

CircleCI allows a total of ten minutes for teardown steps. A checkout failure
before the first run step starts cannot register this teardown, and hard
termination outside CircleCI's supported cancellation/timeout lifecycle cannot
be guaranteed. If cancellation interrupts the probe before its EXIT trap
writes the normal evidence packet, the uploaded packet may be partial; the
teardown validator records that condition as a failure. This mechanism retains
diagnostics but does not prove a cloud-provider VM lifecycle or production
worker acceptance. Production worker execution remains disabled.

Focused configuration-contract tests:

```bash
PYTHONPATH=merged/platform python -m pytest -q merged/platform/tests/test_omnis_worker_vm_teardown_config.py
```


The machine acceptance workflow remains explicitly opt-in: the
`run_omnis_worker_vm_acceptance` pipeline parameter defaults to `false`, and
the workflow runs only when that parameter is set to `true`. Keep the default
disabled; do not add this machine job to ordinary pull-request or nightly
workflows. Trigger it only after an authorized operator has confirmed that the
CircleCI machine executor is eligible and remaining free credits are sufficient.
Do not use a paid fallback.

A green status context alone is not runtime acceptance evidence. The retained
artifact packet must contain `machine-job-execution.json` identifying the
expected machine job and must pass
`validate_omnis_worker_vm_evidence.py` for the same CircleCI build. If the
workflow is not requested, no machine execution is claimed.


## CircleCI project provenance binding

The machine execution record and worker VM isolation evidence both capture the CircleCI project slug from `CIRCLE_PROJECT_USERNAME` and `CIRCLE_PROJECT_REPONAME`. The evidence validator requires both records to agree and requires the exact target `Leonydis138/all-projects`. A matching commit SHA or workflow URL alone is not sufficient to establish repository provenance. Runs from another CircleCI project (including a project with the same commit SHA) are rejected before the artifact packet can be accepted. This is a consistency check over CircleCI-provided metadata, not a cryptographic attestation of the CI provider.


## CircleCI attempt credential exchange route

`omnis/circleci_credential_exchange.py` provides an opt-in FastAPI router factory for `POST /internal/validation/circleci/credential`. The request carries only a canonical attempt UUID and a CircleCI OIDC bearer token; tenant/principal context is resolved by an injected authenticated server-side callback, and the existing PostgreSQL attempt authorizer verifies the persisted triggered pipeline and running worker-job lineage before the existing Ed25519 worker credential protocol issues a short-lived dispatch-claim credential. The router requires HTTPS, rejects extra request selectors and duplicate JSON keys, and returns generic failure details.

The route is intentionally not included in the normal API app. Production use still requires trusted transport identity resolution, pinned CircleCI V3/JWKS configuration, tenant-scoped PostgreSQL wiring, an independently provisioned worker signing keyring, and live acceptance. Unit tests with fake dependencies do not prove deployed identity or RLS configuration.
