# CI and deployment without Vercel

## Continuous integration: CircleCI Free

The repository includes `.circleci/config.yml`. It runs three independent jobs:

1. Monorepo catalog and repository-script validation.
2. OMNIS platform tests against a real PostgreSQL 16 service container.
3. Native Android unit tests and a debug APK build using CircleCI's Android toolchain image.

The configuration does not require a Vercel project, OpenAI key, paid model API, signing secret, or application runtime credential.

### Activate CircleCI

This repository owner must perform the one-time account authorization:

1. Open https://circleci.com/signup/ and choose GitHub as the sign-in provider.
2. Authorize CircleCI to access `Leonydis138/all-projects`.
3. Select the repository in CircleCI Projects and choose **Set Up Project**.
4. Select the existing `.circleci/config.yml` configuration and start the first pipeline.

The CircleCI Free plan currently advertises up to 6,000 build minutes per month on the small Docker resource class, up to five active users, and no credit card requirement. Public open-source Linux builds may qualify for a larger separate allowance; eligibility is determined by CircleCI. Check the account's usage page before enabling any paid plan or add-on.

Official plan details: https://circleci.com/pricing/

CircleCI is independent of GitHub Actions billing. GitHub remains the source-control and pull-request host; CircleCI reports the external build results. GitHub Actions workflows are retained as a secondary path and are not required for CircleCI to run.

### CI boundaries

- PostgreSQL in CI is a disposable service container. No production data is used.
- The Android job produces a debug APK as a pipeline artifact; it is not a signed public release.
- Production signing credentials must be supplied separately through protected CircleCI environment variables when a release-signing workflow is introduced.
- The first CircleCI run is the actual verification. A committed pipeline definition is not evidence that the external account has been connected or that the build passed.

## Application delivery without Vercel

OMNIS is being moved to a native Android client backed by the existing FastAPI service.

- Android client: `apps/mobile/synapse-os`
- Backend: `merged/platform`
- Container deployment: Docker Compose
- Database: PostgreSQL for tenant identity, conversations, usage, evidence and audit storage
- Inference: OpenRouter hosted API (`openrouter/free` by default); no local model host

The Android client requires a reachable HTTPS backend and a tenant-scoped credential. It deliberately rejects plain HTTP and never accepts the legacy shared service administrator token.

The current Compose file binds the API to loopback by default. For a phone to reach it, deploy the backend on a server reachable by the phone and put it behind a correctly configured HTTPS reverse proxy or private tunnel. Keep the OpenRouter key server-side; never expose it to the browser or mobile app.

Vercel is not required for Android installation or backend operation. The APK can be distributed directly after a verified build and appropriate release signing.


## Engineering job ledger

Apply migrations 001–042 in numeric order for the complete production platform, including the tenant job/evidence tables, nonce registry, dispatch ledger, authority guards, durable validation queue, passed-evidence approval gate, and dedicated runtime LOGIN identities, including the isolated dispatch-claim capability. The LOGIN role passwords remain out-of-band and are stored only in their respective service secret stores. The new table uses forced row-level security and stores only proposed changes and human decisions. Grant the application database role only the SELECT/INSERT/UPDATE permissions required by the API; the migration revokes PUBLIC privileges. Do not grant DELETE or direct repository credentials to the API process.

The endpoints require tenant API credentials. All active tenant roles can inspect proposals with `engineering:read`; operators/admins/owners can propose with `engineering:propose`; admins/owners can approve or reject with `engineering:approve`. Operators can submit proposals; admins and owners can approve or reject them. This phase does not execute patches or write Git refs.


## Engineering validation evidence storage

Migration `019_tenant_engineering_validation_evidence.sql` adds an append-only, tenant-scoped evidence ledger. Each record binds a validation report to both the immutable proposal digest and the exact patch digest, records the runner identity/version and execution window, and stores a bounded JSON report with its SHA-256 digest. PostgreSQL independently recomputes the SHA-256 of the patch text held in the proposal and of the persisted report's JSONB text representation before accepting an evidence row. The trigger checks that the parent job is still proposed and takes a `FOR SHARE` row lock while the evidence insert is evaluated. Migration `020_engineering_validation_parent_lock.sql` makes that lock explicit: it conflicts with the reviewer's status update, serializing validation evidence against approval/rejection until the insert transaction commits or rolls back.

The migration intentionally grants no table privileges to PUBLIC and does not add an API endpoint that can claim a validation passed. Production deployment must provision a dedicated non-owner result-collector database role only after the worker has been independently isolated and authenticated. Grant `USAGE` on schema `omnis`; `SELECT` on `tenant_engineering_job`, `tenant_membership`, `principal`, and `tenant`; and `SELECT, INSERT` on `tenant_engineering_validation`. Do not grant `UPDATE`/`DELETE` on the evidence table, or `INSERT` on it to the ordinary OMNIS API role. The collector service principal must be active in the tenant and set both transaction-local tenant/principal context values. The worker itself receives no database credentials or direct database access.

Migration 021 adds the durable one-time manifest nonce registry. It is not part
of the ordinary API role: provision separate non-owner
`omnis_validation_scheduler` and `omnis_validation_collector` roles. The
scheduler registers and consumes each nonce before publishing a dispatch, so it
requires SELECT and INSERT on the nonce table, column-level UPDATE on
`consumed_at`, and EXECUTE on the SECURITY INVOKER consume function. The
collector verifies signed results independently and receives no nonce-table
privileges. Both roles use transaction-local tenant and principal context for
active service principals. The PostgreSQL readiness probe requires the nonce
table to exist with forced RLS and tenant-scoped policies.

Evidence is immutable after insertion. The database rejects evidence for a proposal whose stored digest no longer matches or whose job is no longer in the proposed state. This is a storage boundary, not proof that a runner is trustworthy. The worker foundation now verifies signed patch and normalized source-tree digests before Docker container creation, signs its execution report, and uses an isolated non-API process. Production still requires a deployed authenticated queue consumer/worker transport, disposable VM isolation, independently provisioned worker keys, and end-to-end acceptance before this ledger can be treated as validation proof.

## Isolated engineering validation worker (foundation)

The standalone `omnis.validation_worker.DockerValidationRunner` is the first execution-isolation layer. It is intentionally **not imported by the API**, has no route, has no database writer, and cannot create a Git branch or pull request. It returns a bounded execution report only; it does not mint trusted validation evidence.

Before running it:

1. Provision a dedicated Linux worker host and a dedicated Docker daemon. Do not share that daemon with unrelated workloads: access to a Docker daemon is effectively host-level authority.
2. Run the worker process as a non-root host user. Do not run it in the FastAPI process or give the API container access to the Docker socket.
3. Build and review a validator image containing only the required toolchain, then reference it by immutable `name@sha256:<64-hex-digest>`. Preload the image locally; the runner does not pull images or grant the container network access.
4. Construct `ValidationPolicy` in trusted worker configuration. Its fixed argv command list is not read from a proposal. Proposal text supplies only the patch.
5. Supply a trusted, local repository snapshot. The runner rejects symlinks, enforces a snapshot size/file-count limit, and excludes VCS metadata, dependency caches, common environment files, and common private-key/credential filenames.

Each run uses a disposable container with `--network none`, a read-only root filesystem, dropped Linux capabilities, `no-new-privileges`, a non-root container UID, bounded CPU/memory/PIDs, a size-limited tmpfs workspace, a read-only patch input, a wall-clock timeout, and bounded captured output. The container is forcibly removed after execution. The report binds the run to the copied snapshot digest, immutable Docker image ID, and patch digest. The validator image must already be present locally and must include `git` plus every tool required by its policy.

This is an isolation foundation, not yet a production trust attestation. The PostgreSQL dispatch ledger and durable queue, opt-in scheduler service, immutable GitHub commit/archive intake, private attempt-scoped snapshot/patch artifacts, and signed worker/collector protocol are implemented in code. The queue consumer and remote worker transport are not deployed, and the disposable VM boundary and production worker role are not yet provisioned. The remaining phase must transfer the exact staged artifact to the isolated worker, persist the signed result through the dedicated least-privilege collector, and require a human decision over the exact validated patch digest before any repository write. Never interpret a container exit code alone as proof of trustworthy validation.


The verified-result collector is a separate trusted service, not an API route.
It uses out-of-band scheduler/worker keyrings and a dedicated active tenant
principal; it verifies both signed envelopes before inserting the immutable
validation row and audit event in one transaction. Apply migration 022 after
021. Provision SELECT on tenant, principal, membership, tenant engineering jobs,
and tenant engineering validation; INSERT on tenant engineering validation;
and SELECT/INSERT on tenant audit events to the collector role. Identity-table
reads are needed by the forced-RLS policy subqueries. Pin the collector principal
in trusted service configuration rather than accepting it from a request. Never grant this insert
capability to the ordinary API role. Human approval remains a separate,
digest-bound action.


## Tenant API-key authentication under forced RLS

Migration 029 adds a narrowly scoped `SECURITY DEFINER` lookup for tenant API-key authentication. The `api_credential` and `tenant_membership` tables enforce `FORCE ROW LEVEL SECURITY`, but the principal identifier is not known until after the credential digest is checked. The lookup therefore runs under the migration owner, which must have `BYPASSRLS`, uses a fixed `search_path`, disables row security fail-closed, returns only the authenticated identity projection, and is not executable by `PUBLIC`. Grant execute only to the configured API runtime role (the migration grants it to `omnis_app` when that role exists). Never run the API using the migration owner or a role with `BYPASSRLS`.


## Issuing the initial owner API credential

For a tenant that has already been provisioned without a bearer credential, use the one-time issuer from the platform directory:

```bash
export OMNIS_PROVISIONING_DATABASE_URL='postgresql://...'
export OMNIS_API_KEY_PEPPER='...'
python -m omnis.issue_owner_credential \
  --tenant-id '<tenant-uuid>' \
  --email '<active-owner-email>' \
  --label 'initial-owner' \
  --expires-in-days 90
```

Run this only in a trusted deployment shell with secrets supplied by the secret manager. The provisioning DSN must use the database-owner/provisioning role and must never be set as `OMNIS_DATABASE_URL` for the running API. The command validates the active owner membership, writes the HMAC digest (not the plaintext token), records a tenant audit event, and prints the bearer token once after commit. Store that output in the approved secret manager immediately; do not paste it into chat, commit it, or put it in a browser `VITE_*` variable. The ordinary API process must use the non-BYPASSRLS `omnis_app` role.
