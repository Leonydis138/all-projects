# OMNIS validation worker operations and acceptance

This document describes the current worker-control-plane implementation and the
operational gates that must be satisfied before any production execution is
enabled. The API, scheduler, consumer, and worker are separate trust domains.
A passing unit test or a CI status is not proof of a deployed control plane.

## Implemented repository components

- `PostgresValidationQueue`: tenant-scoped opaque queue, leased delivery,
  renewal, release, acknowledgement, and expiry reaper.
- `ValidationQueueConsumer`: bounded polling, attempt-bound claim and result
  credentials, lease renewal, no release after an ambiguous claim, and
  acknowledgement only after the collector confirms a durable result.
- `WorkerHTTPSControlPlaneClient`: HTTPS-only claim/result transport using
  Python's default certificate and hostname verification. It rejects HTTP,
  URL user-info, and oversized responses.
- `validation_worker_consumer_runtime.py`: fail-closed process builder and
  `python -m omnis.validation_worker_consumer_runtime` entry point.
- `SignedValidationWorker`: verifies scheduler signature, worker audience,
  attempt, source/patch digests, and the exact locally provisioned image and
  command profile before running the fixed argv policy.
- `DockerValidationRunner` independently inspects the exact container ID after
  forced removal. It signs cleanup as verified only when Docker returns the
  exact no-such-object response; a present container, daemon error, malformed
  response, or timeout prevents a successful signed result.
- `RemoteValidationArtifactStore`: fetches attempt-scoped artifacts over the
  dedicated HTTPS transfer endpoint, verifies receipt metadata and patch SHA-256,
  safely extracts the snapshot archive, and recomputes the source-tree digest
  before returning content to the validation worker.
- `DisposableAttemptVMLifecycle`: provider-neutral create/readiness/execute/
  destroy/verify lifecycle guard with evidence callback and provider TTL
  contract. The provider adapter must return timezone-aware `created_at` and
  `expires_at` values from its resource API; the lifecycle validates that the
  reported positive TTL is within 5% of the requested value, capped at 60
  seconds. Before readiness and again after readiness, the lifecycle
  rejects a provider-reported expiry that has already elapsed, preventing
  worker execution on an expired attempt VM. Evidence schema
  v2 separates local `provisioning_started_at` from provider-reported creation
  and expiry timestamps, and never synthesizes a VM creation time from the
  start of the provisioning call. A concrete cloud/provider adapter is still
  required, and the provider TTL policy still needs independent evidence/review.
- Consumer health counters expose last poll, last successful result, failure
  streak, processed/acknowledged/uncertain counts, and readiness state.
- `VerifiedArtifactTransfer` validates allowlisted, attempt-bound artifacts,
  bounded payloads, SHA-256 digests, and backend receipts.
- `HTTPSArtifactTransferBackend` is a concrete standard-library HTTPS client
  for the artifact-transfer protocol. It uses the platform TLS trust store,
  hostname verification, redirect rejection, bearer authentication, bounded
  response reads, and strict receipt metadata. Its endpoint contract is
  documented below. The consumer runtime is wired to this HTTPS client through
  `RemoteValidationArtifactStore`; it requires an explicit HTTPS artifact URL,
  a distinct artifact-transfer signing key, and a private local workspace. The
  service router is independently opt-in and is mounted only when its dedicated
  role, keyring, HTTPS acknowledgement, and private persistent store are configured.

### HTTPS artifact-transfer endpoint contract

The client is configured with an operator-supplied HTTPS base URL. It uses
these fixed paths beneath that base URL:

- `PUT /v1/attempts/{attempt_id}/artifacts/{artifact_name}`: raw artifact
  bytes, with `X-OMNIS-Artifact-SHA256`; the service returns `201 Created`
  and an `application/json` receipt containing exactly `attempt_id`,
  `artifact_name`, `sha256`, and `size_bytes`.
- `GET /v1/attempts/{attempt_id}/artifacts/{artifact_name}`: `200 OK`,
  `application/octet-stream` bytes, and `X-OMNIS-Attempt-ID`,
  `X-OMNIS-Artifact-Name`, `X-OMNIS-Artifact-SHA256`, and
  `X-OMNIS-Artifact-Size` response headers.

The service must verify worker credentials with the dedicated
`WORKER_ARTIFACT_TRANSFER_CREDENTIAL_AUDIENCE`
(`omnis-validation-artifact-transfer`). Claim and result credentials use
different audiences and must not be accepted by the artifact service. The
credential binds the worker and attempt; it does not carry tenant or job
identity. Before either operation, the service must resolve the attempt through
the authoritative dispatch ledger and confirm that the credential's worker is
authorized for that active attempt and its tenant. Never trust tenant/job IDs
supplied by the artifact client as authorization evidence.

The service must reject cross-attempt access, make uploaded objects immutable
for the attempt, and verify the declared digest before acknowledging the
upload. The client rejects redirects, non-identity content encoding,
oversized or truncated responses, malformed receipts, and non-HTTPS URLs.

The endpoint contract and router are implemented, and the consumer runtime
is wired to use the HTTPS client instead of silently falling back to a shared
filesystem. The router remains opt-in and requires its separately provisioned
worker keyring, authoritative attempt authorizer, immutable persistent object
store, dedicated database role, and verified HTTPS termination. The test suite
now includes a real TCP/TLS process-boundary acceptance test for both artifacts;
that is still not proof of a remote cloud-host deployment or production
key/role provisioning. Keep production worker execution disabled until a
separately provisioned cross-host deployment completes the operational checks
below.

### CircleCI OIDC V3 and per-attempt execution direction

`CircleCIOIDCVerifier` supports the legacy V2 claim set and an explicit V3
mode. V3 mode requires an exact checkout source, checkout ref, config source,
and config ref, in addition to the signed issuer, audience, project, workflow,
and job identity checks. This prevents a valid job token from a different
repository or a different pipeline-config repository/ref from being accepted
as the intended worker identity. The verifier also rejects RSA JWKS signing
keys smaller than 2048 bits; signature verification must use a sufficiently
strong key even when the JWKS endpoint is otherwise trusted.

For new CircleCI worker jobs, use `CIRCLE_OIDC_TOKEN_V3`. CircleCI's
default token audience is the organization UUID; the V3 verifier uses that
default unless an explicit custom `audience` is configured. It separately
checks the signed project UUID claim. V2 retains this verifier's legacy
project-UUID audience contract; configure the matching custom audience for
those tokens. The V3 verifier must be configured with the exact expected
config source/ref and checkout source/ref. Never send an OIDC token or worker
credential in pipeline parameters, logs, artifacts, or repository files.

The repository contains the one-shot CircleCI trigger adapter
(`omnis.circleci_pipeline_trigger.CircleCIPipelineTrigger`) and its
PostgreSQL dispatch ledger. It also contains the opt-in HTTPS credential
exchange router factory (`omnis.circleci_credential_exchange`) and the
PostgreSQL-backed `PostgresCircleCIAttemptAuthorizer`, which verifies the
persisted pipeline → workflow → job lineage through the authenticated
CircleCI read API. PR #441 adds parent-attempt lifecycle enforcement so
terminal or abandoned OMNIS attempts cannot obtain new CircleCI worker
credentials. PR #442 adds durable one-time worker claim credential consumption
through migration 038; the production database has the migration applied and
the scheduler role has function-only access. These are implemented code and
database controls, not proof of a live CircleCI run.

The remaining integration gap is explicit: `ValidationSchedulerService` and
`build_validation_scheduler_service_from_env` do not yet reserve and trigger
the CircleCI dispatch record as part of the authoritative attempt lifecycle;
the credential-exchange router is not mounted in production; and a dedicated
one-attempt machine workflow that fetches the staged artifacts, executes the
fixed profile, submits the signed result, and verifies teardown is not yet
operationally accepted. Host-side mTLS identity resolution, trusted OIDC V3
JWKS/provenance configuration, CircleCI read/trigger credentials, tenant-scoped
PostgreSQL role grants, and production keyrings still require independent
provisioning and verification. Do not mark per-attempt VM lifecycle or worker
E2E accepted until those items have real attempt evidence attached to issue
#263.

References:
- CircleCI OIDC tokens: https://circleci.com/docs/guides/permissions-authentication/openid-connect-tokens/
- CircleCI pipeline parameters: https://circleci.com/docs/guides/orchestrate/pipeline-variables/
- CircleCI execution environments: https://circleci.com/docs/guides/execute/executor-intro/

### Artifact transfer contract validation

Run the focused contract suite with:

```bash
PYTHONPATH=merged/platform python -m pytest -q merged/platform/tests/test_validation_artifact_transfer.py
```

The in-memory backend tests cover the success path and reject wrong manifest
digests, cross-attempt reads, unapproved names, noncanonical attempt IDs,
oversized payload limits, and malformed backend receipts (including boolean
values masquerading as a one-byte integer size). These tests validate the
provider-neutral boundary only. They do not prove TLS/authentication for a
remote backend, a live cross-host transfer, or integration with the queue
consumer; those remain operational acceptance blockers.

The upload and download adapters normalize unexpected backend
exceptions to operation-specific generic `ArtifactTransferError` responses
without exposing provider exception text. Existing typed
`ArtifactTransferError` responses are preserved unchanged, and process-level
interruptions are not swallowed. The download adapter accepts only an exact
two-element `(receipt, bytes)` tuple; malformed response envelopes fail
closed.

### Server-side artifact service implementation boundary

`omnis.validation_artifact_service` provides a FastAPI router factory and a private-volume object store. The service accepts only the dedicated artifact-transfer credential audience, verifies the signed worker/attempt binding, then calls an injected authorization adapter before either operation. The adapter is deliberately required at construction time: it must resolve the attempt through the authoritative dispatch ledger and prove that the worker is assigned to that active attempt. A missing or unavailable adapter fails closed. The router does not accept tenant or job identifiers from the client.

The object store accepts only `snapshot.tar` and `patch.diff`, enforces the configured size ceiling and signed SHA-256, creates objects exclusively (no overwrite), uses private directory/file permissions, rejects symlinked attempt directories/files using directory-relative file operations, and fsyncs object and directory writes. Downloads recompute the digest and return the exact transfer-contract metadata headers. HTTP routes reject non-HTTPS requests by default, require octet-stream bodies, reject content encoding, bound streamed request bodies, and disable caching on downloads.

The router is not mounted by default; the API mounts it only when the complete artifact-service configuration is explicitly enabled. The repository includes the concrete least-privilege PostgreSQL dispatch/receipt authorizer and a real TCP/TLS client-to-router test. Production still requires provisioned service credentials/keyrings, a private durable volume, verified external HTTPS termination, and a separately operated cloud-host acceptance proving cross-attempt denial, overwrite denial, digest integrity, and recovery after service restart. The local-volume backend is not a substitute for a reviewed object-storage lifecycle if the deployment platform cannot guarantee persistent private storage.

Focused tests:

```bash
PYTHONPATH=merged/platform python -m pytest -q merged/platform/tests/test_validation_artifact_service.py
```

## Database roles

Provision these as distinct non-owner roles. Do not grant role membership to
`omnis_app`, do not make them table owners, and do not grant SUPERUSER or
BYPASSRLS. Migrations intentionally do not create deployment roles or passwords.

### Queue consumer

The consumer authenticates directly as `omnis_validation_queue_consumer`. It can
read its tenant's dispatch metadata and queue messages and update only lease
columns. Before acknowledging a delivery, it requires the collector's durable
receipt to match the tenant, job, attempt, and terminal status in the signed
worker result. A status mismatch is rejected and the queue lease is retained
for reconciliation; a receipt is not accepted merely because it is terminal. It cannot publish, change dispatch state, or mutate message identity.

```sql
GRANT USAGE ON SCHEMA omnis TO omnis_validation_queue_consumer;
GRANT SELECT ON omnis.tenant, omnis.principal, omnis.tenant_membership,
  omnis.tenant_engineering_job, omnis.tenant_validation_dispatch
  TO omnis_validation_queue_consumer;
GRANT SELECT ON omnis.tenant_validation_dispatch_queue
  TO omnis_validation_queue_consumer;
GRANT UPDATE (available_at, lease_owner, lease_token, lease_expires_at,
  delivery_count, acked_at)
  ON omnis.tenant_validation_dispatch_queue TO omnis_validation_queue_consumer;
```

### Scheduler

The scheduler remains responsible for dispatch preparation, publication,
nonce consumption, and operational terminal transitions. It alone publishes
queue messages and runs the expired-lease reaper. Follow the exact scheduler
grants documented in `migrations/README.md`; do not give scheduler access to
worker private keys.

If the scheduler's dispatch call raises after artifact staging, treat the
publication outcome as uncertain: the signed dispatch may already be persisted
or its queue message may already be committed. The service therefore retains
the attempt artifact and marks the attempt non-reusable instead of deleting
data that a worker may still need. Reconcile the tenant-scoped dispatch ledger,
queue message, and worker/collector evidence before any operator cleanup.
Never delete the artifact merely because the dispatch caller observed an
exception; absence of a successful response is not proof of non-publication.

### Result collector

The collector verifies both signatures and commits validation evidence, audit
append, and terminal dispatch transition in one transaction. Its minimum
required grants include:

```sql
GRANT USAGE ON SCHEMA omnis TO omnis_validation_collector;
GRANT SELECT ON omnis.tenant, omnis.principal, omnis.tenant_membership,
  omnis.tenant_engineering_job, omnis.tenant_validation_dispatch
  TO omnis_validation_collector;
GRANT SELECT, INSERT ON omnis.tenant_engineering_validation
  TO omnis_validation_collector;
GRANT UPDATE (state, completed_at)
  ON omnis.tenant_validation_dispatch TO omnis_validation_collector;
GRANT SELECT, INSERT ON omnis.audit_event TO omnis_validation_collector;
```

The collector must not receive UPDATE/DELETE on immutable evidence or audit
rows, nor UPDATE on dispatch identity columns. The worker receives no database
DSN, database role, or direct database network access.

## Consumer configuration

The runtime builder is disabled unless
`OMNIS_VALIDATION_CONSUMER_ENABLED=true`. It refuses incomplete configuration
and requires the database URL username to be exactly
`omnis_validation_queue_consumer`.

Required settings:

- `OMNIS_VALIDATION_CONSUMER_DATABASE_URL`
- `OMNIS_VALIDATION_CONSUMER_TENANT_ID`
- `OMNIS_VALIDATION_CONSUMER_PRINCIPAL_ID`
- `OMNIS_VALIDATION_CONSUMER_WORKER_ID`
- `OMNIS_VALIDATION_CONSUMER_ID`
- `OMNIS_VALIDATION_CONSUMER_ARTIFACT_ROOT` (absolute private local cache/workspace)
- `OMNIS_VALIDATION_CONSUMER_CLAIM_URL`,
  `OMNIS_VALIDATION_CONSUMER_RESULT_URL`, and
  `OMNIS_VALIDATION_CONSUMER_ARTIFACT_BASE_URL` (HTTPS only)
- `OMNIS_VALIDATION_CONSUMER_CLAIM_CREDENTIAL_PRIVATE_KEY_B64`
- `OMNIS_VALIDATION_CONSUMER_RESULT_CREDENTIAL_PRIVATE_KEY_B64`
- `OMNIS_VALIDATION_CONSUMER_ARTIFACT_CREDENTIAL_PRIVATE_KEY_B64`
- `OMNIS_VALIDATION_CONSUMER_RESULT_SIGNING_PRIVATE_KEY_B64`
- `OMNIS_VALIDATION_CONSUMER_SCHEDULER_PUBLIC_KEYS_JSON`
- `OMNIS_VALIDATION_CONSUMER_RESULT_WORKER_IDS_JSON`
- `OMNIS_VALIDATION_CONSUMER_PROFILES_JSON`

Private keys must be unique, generated by the operator, stored in a secret
manager, rotated, and never committed to the repository or passed as command
line arguments. The result-signing key ID must map to the configured worker ID.
The artifact-transfer public key must be provisioned in the artifact service
keyring for this exact worker identity; it must not be reused as the claim,
result-submission, or result-signing key.
Profile commands are fixed operator-owned argv arrays; their canonical digest
must equal the signed scheduler profile. Never construct a profile from job
proposal text.

Example profile shape (replace every value with reviewed, pinned values):

```json
{
  "python-ci": {
    "profile_version": "1.0.0",
    "image_digest": "sha256:<64 lowercase hex characters>",
    "command_sha256": "<64 lowercase hex characters>",
    "image_repository": "ghcr.io/your-org/omnis-validator",
    "commands": [["python", "-m", "pytest", "-q"]]
  }
}
```

Start the process only after the dedicated VM host, Docker daemon, private
local artifact cache, API ingress, keyrings, and role grants have been reviewed:

```bash
PYTHONPATH=merged/platform python -m omnis.validation_worker_consumer_runtime
```

This process is a queue consumer and Docker runner on its host. It is not, by
itself, a per-attempt VM provisioner. The provider-neutral lifecycle manager
must be connected to a concrete provisioner/remote execution adapter before
the per-attempt VM requirement is accepted.

### Per-attempt VM teardown regression tests

Run the focused lifecycle contract suite with:

```bash
PYTHONPATH=merged/platform python -m pytest -q merged/platform/tests/test_validation_vm_lifecycle.py
```

The lifecycle guard always performs an independent provider existence lookup after a destroy attempt, including when the destroy request raises. Ordinary exceptions and process-level interruptions (`KeyboardInterrupt`, `SystemExit`, or `GeneratorExit`) from destroy/verification callbacks are captured long enough to attempt the lookup and append lifecycle evidence. If destroy is interrupted but the lookup explicitly returns `False`, removal is recorded; the original interruption is then re-raised. If verification is interrupted, teardown remains unverified and fails closed after evidence is attempted. Only an exact lookup returning `False` proves removal; a still-present VM or a failed lookup leaves teardown unverified. An uncatchable process kill or host loss can still prevent in-process evidence recording, which is why provider-enforced TTL and an external janitor remain mandatory.

## Lease and failure semantics

| Condition | Required behavior |
|---|---|
| Explicit claim rejection (definitive 4xx) | Release the unclaimed lease with bounded delay |
| Claim timeout or transport failure | Do not release; claim may have committed |
| Worker process crash after claim | Lease expires; scheduler reaper marks the attempt infrastructure_error |
| Lease renewal failure | Stop result submission and acknowledgement |
| Signed result accepted | Acknowledge with the exact current lease token |
| Result submission timeout | Do not acknowledge; collector idempotency and scheduler reaper reconcile |
| Acknowledgement failure after result commit | Reaper observes terminal state and acknowledges |
| VM destroy request fails | Independently query the exact VM ID; accept teardown only if the provider confirms absence, otherwise fail acceptance and alert operator |
| SIGTERM/SIGINT before claim | Release the unclaimed lease and stop polling |
| SIGTERM/SIGINT after claim | Signal the runner, kill/remove the sandbox, submit a signed blocked result, then acknowledge only after collector acceptance |
| Evidence sink unavailable | Fail closed; do not report cleanup accepted |

Never automatically rerun a claimed attempt. Retry requires a fresh attempt ID,
nonce, manifest signature, and queue message.

## Deployment network and identity policy

Before enabling either API ingress flag, verify outside the application:

1. Public ingress terminates TLS with a valid certificate and strict TLS policy.
2. ASGI receives HTTPS scheme only from a trusted reverse proxy; untrusted
   clients cannot spoof forwarded-proto headers.
3. API-to-database traffic uses TLS and dedicated scheduler/collector roles.
4. Worker-to-control-plane egress is restricted to the exact HTTPS API origin.
5. Worker VM inbound access is denied except an authenticated, short-lived
   management channel; no public SSH or shared Docker socket.
6. Worker VMs have no route to PostgreSQL, cloud metadata services, or other
   tenant networks.
7. Workload identity keys are unique per worker, attempt-bound, short-lived,
   revocable, and rotated; the worker identity is not read from request data.
8. Snapshot and patch transfer uses a private volume with 0700 directories and
   0600 files, or a separately implemented authenticated artifact endpoint.
   Do not expose the shared artifact root over an unauthenticated file server.

The HTTPS settings in application configuration are operator assertions, not
proof of the actual ingress or network topology. Capture ingress configuration,
firewall/security-group rules, workload identity mapping, and negative network
probe outputs as deployment evidence.

## Health, recovery, and cleanup

Monitor at minimum:
- consumer process liveness and readiness;
- last successful poll and last accepted result;
- consecutive poll/transport errors;
- queue depth, oldest available message age, lease age, and delivery count;
- expired lease reaper count and terminal failure codes;
- result collector rejection/duplicate counts;
- VM create/readiness/destroy latency and orphan count;
- artifact volume capacity and stale attempt directories;
- Docker daemon health, image digest drift, and sandbox cleanup failures.

Alert on five consecutive poll failures, any orphan VM, any unverified teardown,
an expired running lease, a worker identity mismatch, or a failed evidence/audit
transaction. Recovery is operator-driven: inspect the dispatch/queue/collector
state, preserve evidence, verify the VM is gone, and create a new attempt only
after the previous attempt is terminal and reconciled.

The current consumer health snapshot is an in-process API, not a deployed
metrics endpoint or durable heartbeat. SIGTERM/SIGINT is propagated to the
active runner; the runner terminates its container and returns a signed
blocked result before acknowledgement when the lease remains valid. Production
monitoring still needs a service supervisor and metrics/log export integration.

## Acceptance evidence checklist

A production acceptance packet must include:

- CircleCI machine run URL, job execution identity, and all stored artifacts;
- actual VM provider resource ID, provider TTL, create/readiness/destroy events,
  and independent post-destroy lookup for each validation attempt;
- artifact SHA-256 manifest before and after transfer;
- successful and negative mTLS/HTTPS identity tests and outbound-denial probes;
- worker claim, lease-renewal, cancellation, crash, expiry, result-submit, and
  terminal-ack trace for a single test attempt;
- signed manifest and signed result documents with attempt/worker/digest binding;
- PostgreSQL 16 test report using the dedicated non-owner roles and two tenants;
- audit/evidence rows and transaction rollback evidence on injected failures;
- cleanup/recovery drill, health snapshots, and zero orphan resources.

Do not mark this checklist accepted based solely on a unit test, mocked database
adapter, successful status context, or a configuration flag.


The CircleCI machine/Docker acceptance workflow runs only for an API
trigger with `run_omnis_worker_vm_acceptance=true` and
`confirm_omnis_worker_vm_costs=I_CONFIRMED_CIRCLECI_FREE_CREDITS`. The
confirmation is an enum whose default is `not-confirmed`. Set it only after
verifying machine-executor eligibility and remaining free credits; never use a
paid fallback or top up credits for this acceptance.

## Opt-in DigitalOcean host acceptance

The repository includes a separate, manually opted-in CircleCI workflow for a
single disposable DigitalOcean host. It is deliberately excluded from normal
CI and scheduled validation. It exercises the existing Docker isolation probe
on a real Ubuntu 24.04 droplet; it does **not** claim to complete queue,
scheduler, signed-result collector, tenant-authenticated, or per-attempt
remote-worker acceptance.

### One-time CircleCI setup

1. Create a restricted CircleCI context named
   `digitalocean-worker-acceptance`.
2. Add `DIGITALOCEAN_TOKEN` to that context as a masked secret. The token must
   be able to create/delete droplets, firewalls, and account SSH keys. Do not
   put it in repository variables, source files, command arguments, or logs.
3. Restrict context access to the maintainers authorized to incur the
   approved test spend. Do not attach this context to the normal
   `omnIs-platform` or nightly workflows.
4. Confirm the DigitalOcean account has capacity for a
   `fra1` / `s-2vcpu-4gb` Ubuntu 24.04 droplet.

### Manual execution

Trigger the CircleCI pipeline through the API on the reviewed branch
with `run_omnis_digitalocean_worker_acceptance=true` and
`confirm_omnis_digitalocean_worker_costs=I_APPROVE_DIGITALOCEAN_TEST_SPEND`.
The confirmation enum defaults to `not-confirmed`, and the workflow also
requires `pipeline.trigger.type=api`. An automatic GitHub/webhook pipeline
cannot provision the billable droplet even if it receives the run flag. The
dedicated job uses the protected context, creates a one-use Ed25519 SSH key,
and creates a firewall allowing SSH only from the CircleCI runner's observed
public IPv4.
The droplet is tagged `omnis-worker-acceptance`; no SSH key or API token is
committed to the repository.

The job has a 40-minute command deadline (inside a 45-minute no-output
threshold). It records the provider resource ID, public address, SSH host-key
fingerprint, remote isolation evidence, and cleanup outcomes as CircleCI
artifacts. The script's EXIT/INT/TERM cleanup deletes the droplet, verifies
that the provider no longer returns it, then deletes the firewall and
temporary SSH key. If droplet deletion cannot be verified, it deliberately
retains the firewall and SSH key for operator investigation rather than
removing the inbound guard.

Before the artifact directory is retained, the job runs
`scripts/ci/validate_omnis_digitalocean_worker_evidence.py`. The validator
requires the lifecycle and host records to identify the expected CircleCI
project and agree on the workflow/build/job/commit identity; binds the
DigitalOcean droplet, IPv4, firewall, and SSH host-key fingerprint across the
records; requires provider-side absence verification for the droplet, firewall,
and temporary SSH key; checks the remote Docker inspect and four isolation
assertions; and verifies SHA-256 digests for the remote evidence files. The
regression suite is
`merged/platform/tests/test_omnis_digitalocean_worker_evidence.py`.

The SHA-256 manifest is an integrity/cross-file consistency check generated by
the CircleCI runner. It is not a provider-signed attestation and does not
authenticate the initial SSH host key independently of the current
`ssh-keyscan` trust-on-first-use procedure.

### Important cleanup and cost limitation

DigitalOcean droplets do not receive a provider-enforced auto-delete TTL from
this workflow. Cleanup is performed by the CircleCI runner. A forced runner
termination, infrastructure outage, or loss of API connectivity can prevent
the cleanup trap from completing and leave a billable droplet. The 40-minute
command deadline is not a provider-side spending cap or guaranteed deletion
timer. An operator must inspect the lifecycle artifact and DigitalOcean
resource inventory after every run; delete any orphaned resource manually.
Do not treat this workflow as production-safe unattended provisioning until
an independent provider-side janitor/reaper is deployed and tested.

The droplet firewall restricts inbound access to SSH from the runner. Outbound
traffic is allowed for cloud-init package installation and Docker image pulls;
the actual acceptance container is run with Docker `--network none`,
read-only root filesystem, dropped capabilities, no-new-privileges, and
resource limits.

A successful run proves a real DigitalOcean host booted, ran the bounded
Docker isolation probe, and was deleted with provider-side absence verified.
It does not prove that OMNIS's queue consumer, control-plane transport,
artifact handoff, workload identity, PostgreSQL roles, or signed result
collection are deployed and operational.


## PostgreSQL authorization for artifact transfer

Migration 034 adds the non-disclosing
`omnis.authorize_validation_artifact_transfer(uuid, text)` capability.
The artifact service's `PostgresValidationArtifactAuthorizer` calls only this
function; it does not receive tenant or job identifiers and has no direct
dispatch-table grant. The function returns true only when exactly one ledger
row exists globally for the attempt, the worker ID matches, and the dispatch
state is `published` or `running`. It denies terminal, unknown, ambiguous,
and cross-tenant-collision attempts. Database errors propagate to the HTTP
boundary, which returns an authorization-unavailable response rather than
allowing transfer.

Provision a separate non-owner database login named
`omnis_validation_artifact_service` through the deployment's secret-management
process, with `NOSUPERUSER NOBYPASSRLS`. Apply migration 034 after provisioning
the role so the migration can grant schema usage and function execution.
If the role is provisioned later, apply those two grants explicitly. Do not
grant this role SELECT on the dispatch table, membership tables, or job tables;
do not grant ownership, role membership, BYPASSRLS, or superuser. Configure
the service connection factory to authenticate as this role, for example
using the deployment's secret-backed DSN and psycopg connection factory.
Never accept the DSN or database role from a worker request.

The SQL function is SECURITY DEFINER, owned by the BYPASSRLS migration owner,
uses a fixed search_path and row_security=off, and returns only a boolean.
Migration 034 fails if its migration owner cannot bypass RLS; this is
intentional because the dispatch table uses FORCE ROW LEVEL SECURITY. The
function is revoked from PUBLIC. The service router remains unmounted by
default: this adapter and migration establish the authorization component,
not production readiness. Persistent private storage, HTTPS/proxy trust,
key provisioning, service-role deployment, and cross-host acceptance remain
separate prerequisites.


## Opt-in artifact transfer ingress

The FastAPI gateway can mount the attempt-scoped artifact router at
`/v1/attempts/{attempt_id}/artifacts/{artifact_name}` only when
`OMNIS_VALIDATION_ARTIFACT_TRANSFER_ENABLED=true` and every required setting
below is provisioned. The default is disabled. Partial settings without the
enable flag are rejected rather than silently ignored.

Required deployment settings:

- `OMNIS_VALIDATION_ARTIFACT_HTTPS_TERMINATION_CONFIRMED=true`: operator
  acknowledgement that a trusted ingress terminates HTTPS and that the ASGI
  scheme cannot be spoofed by untrusted forwarded headers.
- `OMNIS_VALIDATION_ARTIFACT_DATABASE_URL`: secret-backed PostgreSQL DSN
  authenticating directly as `omnis_validation_artifact_service`, with
  `sslmode=verify-full`. Never reuse `OMNIS_DATABASE_URL`, scheduler,
  collector, queue-consumer, or API credentials.
- `OMNIS_VALIDATION_ARTIFACT_STORE_ROOT`: absolute non-root path on a durable
  private volume. Symlink components are rejected; the final directory must
  exclude all group/other permissions (0700 or stricter).
- `OMNIS_VALIDATION_ARTIFACT_WORKER_PUBLIC_KEYS_JSON`: JSON map from each
  SHA-256 public-key ID to canonical base64url Ed25519 public-key bytes.
- `OMNIS_VALIDATION_ARTIFACT_WORKER_IDS_JSON`: JSON map with exactly the same
  key IDs and their provisioned worker identities.

The runtime validates the dedicated DSN username and TLS verification mode,
key encodings and key-ID fingerprints, exact key/worker mapping, HTTPS
acknowledgement, and storage path before returning a router. The database
connection is lazy and uses the dedicated role. The artifact credential
audience is distinct from claim and result audiences. The router remains
unmounted unless explicitly enabled; do not enable it until the database role,
trusted ingress, durable volume, worker keyring, and cross-host acceptance
evidence are independently verified.

The HTTPS worker client uses the API origin as its base URL and appends
`/v1/attempts/{attempt_id}/artifacts/{artifact_name}`. Do not add a redirecting
path prefix unless the ingress forwards that prefix unchanged to the FastAPI
application.


## Scheduler remote artifact upload runtime

The isolated scheduler can now be configured to upload prepared artifacts over HTTPS
before queue publication. These settings are optional as a complete group; if any is
present, all are required:

- `OMNIS_VALIDATION_SCHEDULER_ARTIFACT_BASE_URL`: HTTPS origin of the artifact service
- `OMNIS_VALIDATION_SCHEDULER_ARTIFACT_PRIVATE_KEY_B64`: separate Ed25519 seed, encoded as canonical unpadded base64url
- `OMNIS_VALIDATION_SCHEDULER_ARTIFACT_SCHEDULER_ID`: operator-provisioned scheduler identity

The artifact-upload key must be distinct from the manifest-signing key. The runtime
issues a short-lived credential scoped to the exact attempt and worker, uploads
`snapshot.tar` and `patch.diff`, and validates both exact receipts before allowing
the orchestrator to publish the queue message. A partial upload, transport ambiguity,
identity mismatch, or receipt mismatch fails closed; the prepared attempt is retained
for reconciliation and must not be reused.

The artifact service must independently provision the matching public key and map its
key ID to the same scheduler identity. The service's upload authorization remains
bound to a globally unique prepared dispatch and its assigned worker. This runtime
wiring does not provision production secrets, change service roles, or enable worker
execution by itself.


### Durable artifact receipt verification

The worker artifact download endpoint does not rely only on filesystem immutability.
After reading an object, it calls the artifact-service-only
`omnis.authorize_validation_artifact_receipt` capability with the authenticated
worker ID, attempt ID, artifact name, and the stored object's computed SHA-256 and
size. The database requires one globally unique published/running dispatch and
an exact matching immutable receipt. A missing/mismatched receipt returns not
found; a database outage returns service unavailable. The artifact-service role
receives only function EXECUTE and no direct dispatch or receipt-table access.


### Real HTTPS transport acceptance

Run the real socket/TLS acceptance suite with:

```bash
PYTHONPATH=merged/platform python -m pytest -q merged/platform/tests/test_validation_artifact_live_https.py
```

This test starts the actual FastAPI artifact router in a separate Uvicorn server
thread with a generated localhost certificate, trusts only that certificate in
the test process, and sends uploads/downloads through the production
`HTTPSArtifactTransferBackend` using its real urllib and TLS stack. It exercises
both `snapshot.tar` and `patch.diff`, signed attempt credentials, receipt
verification, manifest-digest rejection, and cross-attempt denial. It proves a
real TCP/TLS process boundary in CI, not a remote cloud-host deployment or
production PostgreSQL role/key provisioning. Those remain separate operational
gates.


## CircleCI attempt-bound worker credential exchange

The opt-in FastAPI router factory `omnis.circleci_credential_exchange.create_circleci_credential_exchange_router` exposes `POST /internal/validation/circleci/credential`. It accepts only `{\"attempt_id\": \"<canonical UUID>\"}` and a CircleCI OIDC bearer token. It rejects plain HTTP, duplicate JSON keys, oversized requests/tokens, and caller-supplied tenant, principal, worker, or pipeline selectors. Tenant/principal scope comes only from an injected authenticated server-side resolver; the resolved scope is used to construct the PostgreSQL attempt authorizer only after the CircleCI OIDC signature has been verified. A successful exchange returns an existing-protocol worker bearer credential with the dispatch-claim audience and a maximum 300-second lifetime (default 120 seconds).

This is a route factory, not an enabled endpoint. The host still must supply trusted mTLS/transport identity resolution, CircleCI V3 verifier with pinned checkout/config refs and trusted JWKS retrieval, a tenant-scoped authorizer factory, and an out-of-band worker signing key/public-key mapping. Do not mount the route or enable CircleCI triggering until those dependencies and PostgreSQL/RLS behavior are verified in the target environment.


## Opt-in CircleCI scheduler path (implementation in review)

The scheduler runtime now supports a disabled-by-default CircleCI publisher mode.
Set `OMNIS_VALIDATION_SCHEDULER_CIRCLECI_ENABLED=true` only after the CircleCI
project, pipeline definition, API token, scheduler role, signing keys, artifact
uploader, and worker claim endpoint have been provisioned. Its pinned settings
are `OMNIS_CIRCLECI_PROJECT_ID`, `OMNIS_CIRCLECI_PROJECT_SLUG`,
`OMNIS_CIRCLECI_PIPELINE_DEFINITION_ID`, `OMNIS_CIRCLECI_CHECKOUT_SOURCE`,
`OMNIS_CIRCLECI_CHECKOUT_REF`, `OMNIS_CIRCLECI_CONFIG_SOURCE`,
`OMNIS_CIRCLECI_CONFIG_REF`, and `OMNIS_CIRCLECI_API_TOKEN`.
The optional request timeout is `OMNIS_CIRCLECI_TIMEOUT_SECONDS`.

When enabled, the publisher persists the CircleCI dispatch mapping, advances
the generic parent attempt to `published`, and only then sends the external
pipeline request. It does not also publish to the generic validation queue;
this prevents two independent consumers from claiming the same attempt. A
trigger rejection or uncertain outcome abandons the parent attempt, and the
attempt must never be retried with a new pipeline under the same UUID.

The CircleCI worker claim endpoint is separate from the queue-consumer route:
`POST /v1/internal/validation/circleci/dispatch/claim` accepts only
`{"attempt_id":"<canonical UUID>"}`. Its worker identity comes exclusively
from the verified, attempt-bound bearer credential. Migration 039 provides
the `omnis_validation_worker_claim` NOLOGIN capability role, which has
function EXECUTE but no dispatch-table or queue-table access. A separate
`omnis_validation_worker_claim_login` role must be provisioned with membership
in that group and supplied through
`OMNIS_CIRCLECI_WORKER_CLAIM_DATABASE_URL`. The route is disabled unless
`OMNIS_CIRCLECI_WORKER_CLAIM_ENABLED=true`,
`OMNIS_CIRCLECI_WORKER_CLAIM_HTTPS_TERMINATION_CONFIRMED=true`, the dedicated
DSN, public-key ring, and worker mapping are all present.

This code path is not production-enabled. The production Neon database has
migration 038 applied; migration 039 and the dedicated LOGIN credential are
still pending review/provisioning. The Render API does not yet have the CircleCI
scheduler or claim-route environment settings. Do not set either feature flag
until the CircleCI worker workflow, OIDC exchange route, result callback,
artifact transfer, free-credit approval, and per-attempt teardown checks are
all operationally verified.
