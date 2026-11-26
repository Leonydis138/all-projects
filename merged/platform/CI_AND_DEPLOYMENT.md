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
- Inference: operator-managed Ollama on a private network

The Android client requires a reachable HTTPS backend and a tenant-scoped credential. It deliberately rejects plain HTTP and never accepts the legacy shared service administrator token.

The current Compose file binds the API to loopback by default. For a phone to reach it, deploy the backend on a server reachable by the phone and put it behind a correctly configured HTTPS reverse proxy or private tunnel. Do not expose the unauthenticated Ollama port to the internet.

Vercel is not required for Android installation or backend operation. The APK can be distributed directly after a verified build and appropriate release signing.


## Engineering job ledger

Apply migrations 001–021 in numeric order, including `018_tenant_engineering_jobs.sql` and `021_tenant_validation_nonce_registry.sql`. The new table uses forced row-level security and stores only proposed changes and human decisions. Grant the application database role only the SELECT/INSERT/UPDATE permissions required by the API; the migration revokes PUBLIC privileges. Do not grant DELETE or direct repository credentials to the API process.

The endpoints require tenant API credentials. All active tenant roles can inspect proposals with `engineering:read`; operators/admins/owners can propose with `engineering:propose`; admins/owners can approve or reject with `engineering:approve`. Operators can submit proposals; admins and owners can approve or reject them. This phase does not execute patches or write Git refs.


## Engineering validation evidence storage

Migration `019_tenant_engineering_validation_evidence.sql` adds an append-only, tenant-scoped evidence ledger. Each record binds a validation report to both the immutable proposal digest and the exact patch digest, records the runner identity/version and execution window, and stores a bounded JSON report with its SHA-256 digest. PostgreSQL independently recomputes the SHA-256 of the patch text held in the proposal and of the persisted report's JSONB text representation before accepting an evidence row. The trigger checks that the parent job is still proposed and takes a `FOR SHARE` row lock while the evidence insert is evaluated. Migration `020_engineering_validation_parent_lock.sql` makes that lock explicit: it conflicts with the reviewer's status update, serializing validation evidence against approval/rejection until the insert transaction commits or rolls back.

The migration intentionally grants no table privileges to PUBLIC and does not add an API endpoint that can claim a validation passed. Production deployment must provision a dedicated validation-worker database role only after the worker has been independently isolated and authenticated. Grant `USAGE` on schema `omnis`; `SELECT` on `tenant_engineering_job`, `tenant_membership`, `principal`, and `tenant`; and `SELECT, INSERT` on `tenant_engineering_validation`. Do not grant `UPDATE`/`DELETE` on the evidence table, or `INSERT` on it to the ordinary OMNIS API role. The worker identity must be an active tenant principal and set both transaction-local tenant/principal context values.

Evidence is immutable after insertion. The database rejects evidence for a proposal whose stored digest no longer matches or whose job is no longer in the proposed state. This is a storage boundary, not proof that a runner is trustworthy: a production worker still needs authenticated execution, network/filesystem/resource isolation, patch-digest verification, and independently verifiable report hashing before this ledger can be treated as validation proof.


## Validation nonce adapter

The isolated worker adapter is `omnis.tenant_validation_nonce.TenantValidationNonceStore`. It provisions a cryptographically random 256-bit nonce, persists only its SHA-256 digest, and returns the raw nonce once to the scheduler for inclusion in the signed manifest. The collector must first verify the manifest signature, expected tenant, attempt, audience, and expiry; only then call `consume()`. The database function atomically rejects missing, expired, mismatched, and replayed capabilities. The adapter is not imported by the public API and does not execute patches or verify manifest signatures itself.

Unit tests for the adapter run with `pytest -q tests/test_validation_nonce.py`. PostgreSQL migration tests separately exercise tenant isolation, expiry, one-time use, and concurrent replay. These checks validate the storage adapter contract; they do not establish that a production scheduler, signing key, or disposable worker has been deployed or independently secured.
