# Repository roadmap

This roadmap describes the next engineering stages for the unified monorepo. Work is sequenced by dependency and risk; a phase is complete only when its acceptance criteria are met and recorded in the repository.

## 1. CI and repository integrity

**Objective:** make the root catalog the single source of truth and ensure CI reports real failures.

- [x] Point GitHub Actions at the root `projects.json` and `scripts/projects.sh`.
- [x] Validate every catalog entry, supported project kind, and resolved project directory.
- [x] Propagate failures across all selected projects instead of allowing a pipeline/subshell to return success.
- [x] Cover Node, Expo, pnpm, Python, static-site, and Android catalog entries with the appropriate validation path.
- [ ] Add deterministic lockfiles and pinned toolchains to projects that currently rely on floating dependency resolution.
- [x] Add per-project test/build capability metadata so CI can distinguish executable tests, structural checks, absent suites, and deferred validation.
- [x] Establish a weekly scheduled full validation run and retain machine-readable Turbo task-graph and OMNIS platform JUnit test artifacts.

**Exit criteria:** a deliberately failing project command fails the workflow; catalog drift fails before matrix execution; skipped checks are labelled and never reported as passed tests.

## 2. OMNIS platform reliability

**Objective:** preserve tenant isolation and durable evidence while improving operational confidence.

- [x] Execute the complete PostgreSQL migration sequence against a clean PostgreSQL 16 database in CI, including migration 004's non-transactional index creation and migration 026's queue triggers; the `postgres-migrations` CircleCI job passed on the 2026-11-28 integration pipeline.
- [ ] Expand integration coverage for tenant identity, actor-attributed audit events, evidence writes, assistant conversations, and usage metering.
- [ ] Verify quota enforcement under concurrent requests and prove failed/rolled-back requests do not double-charge usage.
- [x] Evaluate minute/month boundaries using one wall-clock decision timestamp captured after the per-tenant metering lock, and persist that same timestamp to usage events and counters.
- [x] Document encrypted PostgreSQL backup/restore and post-restore evidence/audit-chain verification.
- [ ] Perform and record an isolated recovery exercise before treating PostgreSQL recovery as production-verified.
- [ ] Add operational health signals for database readiness, migration compatibility, and storage durability without exposing sensitive internals.

**Exit criteria:** clean-database migrations and tenant-isolation tests run in CI; restore and integrity checks are reproducible from documented commands and an isolated recovery exercise is recorded.

## 3. Project integration and ownership

**Objective:** turn the catalog into a reliable map of the maintained monorepo rather than a list of copied directories.

- [ ] Assign each catalog entry an owner, lifecycle state, and supported commands.
- [ ] Identify duplicate originals under `merged/sources` versus maintained root paths; document the canonical location for each project.
- [ ] Remove stale generated artifacts, copied dependency trees, and accidental build outputs after owner review.
- [ ] Standardize environment examples, secret handling, contribution instructions, and license metadata.
- [ ] Add repository-wide checks for oversized files, committed databases, secrets, and generated artifacts.

**Exit criteria:** every active project has a canonical path, an owner, a reproducible setup path, and an explicit test/build status.

## 4. Release and operational governance

**Objective:** make changes traceable and releases repeatable.

- [x] Adopt pull-request templates with scope, risk, migration, test evidence, and rollback sections.
- [ ] Define versioning and release notes for OMNIS and independently deployable applications.
- [ ] Add dependency update automation with lockfile review and CI gates.
- [ ] Document incident response, security reporting, and release rollback ownership.

**Exit criteria:** a release can be built, verified, deployed, and rolled back using repository documentation alone.

## Current constraints

- Vercel deployment checks are currently blocked by the account-level `build-rate-limit`; this is an infrastructure/quota limitation, not a passing deployment. Re-run deployment verification after the quota resets or plan limits change.

- The Android client is compiled, unit-tested, and assembled as a debug APK in the CircleCI Android job. A checked-in Gradle wrapper remains a reproducibility improvement; the current job uses Gradle installed in the Android build image. A debug APK build is not a signed release or a physical-device validation.
- Static projects are checked for an HTML entry point; this is structural validation, not a browser-based functional test.
- A successful dependency installation or a command ending in `--if-present` is not evidence that a project has a test suite. Project-level test capability metadata remains an outstanding task.
- OMNIS PostgreSQL integration remains a separate CircleCI job because it requires a PostgreSQL service and the platform's migration/test environment. The clean migration-chain job and platform integration-test job both passed on 2026-11-28.

## 5. Free-model inference and autonomous engineering

**Objective:** make AI capabilities usable without paid hosted inference and provide a governed path from analysis to tested code changes.

- [x] Replace the mandatory Anthropic assistant dependency with OpenRouter's hosted API; use the free model router by default.
- [x] Keep inference provider configuration separate from tenant conversation storage and COVENANT governance.
- [x] Expose only non-secret model/provider metadata to the UI; keep provider URLs and credentials out of browser responses.
- [x] Document OpenRouter server-side configuration and free-tier limitations.
- [ ] Add retrieval-backed web research with source provenance, SSRF controls, and tenant-scoped evidence.
- [ ] Implement a sandboxed code-change proposal pipeline: repository snapshot, patch generation, isolated tests, security review, human approval, and pull request creation.
- [ ] Add durable agent jobs, cancellation, budgets, replayable traces, and per-tenant usage controls.

**Exit criteria:** assistant inference works against a locally hosted free model without any paid provider key; autonomous code changes cannot reach a protected branch without tests, policy checks, and explicit approval.

## 5A. CodeEvolve code intelligence

**Objective:** integrate code analysis as a tenant-governed OMNIS capability without executing or mutating submitted source.

- [x] Add deterministic, bounded static findings for Python and JavaScript/TypeScript.
- [x] Persist analysis digests and findings in an append-only tenant-RLS PostgreSQL ledger; do not retain submitted source.
- [x] Expose tenant-authenticated, permission-gated and audited analysis/list endpoints.
- [ ] Run unit, API, migration/RLS and full platform CI against a clean PostgreSQL 16 database.
- [ ] Replace legacy CodeEvolve mock AI/research fallbacks and unsafe regex source rewrites before connecting its UI to the production OMNIS API.
- [ ] Add parser-backed language adapters and reproducible benchmark workers behind the isolated validation boundary; no automatic patch application.

**Exit criteria:** each stored result is reproducible from its source digest and analyzer version; tenant isolation is proven; no source executes or changes during analysis; unavailable model or database dependencies fail explicitly.

## 5B. TITAN Ω workspace integration

**Objective:** preserve the TITAN Ω desktop workspace as a maintained app in the monorepo and expose it through OMNIS without misrepresenting local simulations as production services.

- [x] Import the standalone 13K-line browser workspace at `apps/web/titan-omega`; retain upstream source provenance.
- [x] Register TITAN Ω in the root project catalog and OMNIS catalog discovery.
- [x] Serve the app through the OMNIS static gateway at `/sites/titan-omega/`.
- [x] Disable same-origin arbitrary JavaScript execution in the imported Code Editor; retain editing until an isolated runner is reviewed.
- [x] Document the local-first storage and simulation boundaries.
- [ ] Run the complete project catalog, OMNIS unit/API and PostgreSQL test suites.
- [ ] Perform isolated-browser desktop/mobile smoke tests, accessibility checks, and a full lifecycle/timer audit.
- [ ] Implement tenant-authenticated workspace sync only after the identity provider and database deployment are configured; preserve offline profiles and explicit conflict resolution.
- [ ] Add export/restore and account-isolation acceptance tests before enabling cloud sync.

**Exit criteria:** the app is served through OMNIS, retains its local-first functionality, cannot execute arbitrary code in its own origin, and any future account sync is proven tenant-isolated and conflict-safe.

## 6. Operator experience and governed automation

**Objective:** make OMNIS a usable control plane rather than API-only infrastructure.

- [x] Replace the legacy console with a responsive operator UI for live health, catalog discovery, local assistant inference, COVENANT decisions, controlled source acquisition, evidence verification, and audit inspection.
- [x] Add OMNIS Command as a dedicated mobile-responsive engineering operator app with live catalog discovery, tenant identity, proposal review, governance, evidence, and audit views.
- [x] Add permission-aware tenant controls and a static code-intelligence workspace with bounded UTF-8 input, append-only analysis history, source digests, and non-execution guarantees.
- [x] Keep API credentials in page memory only; do not persist tokens in browser storage or expose provider credentials to the UI.
- [ ] Add streaming assistant responses with cancellation and bounded context, preserving tenant isolation and server-side usage accounting.
- [ ] Implement a governed engineering workspace with inspect → plan → diff → validate → human approval → apply; never execute model-generated code directly in the running service.
- [x] Add a durable tenant-scoped engineering proposal ledger with immutable content digests and auditable human approval/rejection.
- [x] Add append-only, tenant-scoped validation evidence storage bound to proposal and patch SHA-256 digests; keep writes unavailable to the public API role.
- [ ] Attach per-task validation output, security findings, and evidence references to each engineering proposal.
- [ ] Add connector health and operator-visible capability discovery for configured integrations, with explicit unavailable states.

**Exit criteria:** operators can execute the supported workflows from the console using live services; all writes are authenticated, authorized, reviewable, and auditable; no fake service health or synthetic operational data is displayed.



## 7. Native mobile application and independent CI

- [x] Replace the Synapse OS demonstration lock screen and fabricated dashboard values with a real OMNIS Android client.
- [x] Authenticate through tenant-scoped credentials; encrypt credentials with Android Keystore and disable application backup.
- [x] Connect mobile screens to live tenant identity, usage, persistent assistant conversations, and controlled source acquisition APIs.
- [x] Add a CircleCI Free pipeline for catalog validation, PostgreSQL-backed platform tests, and Android APK build/test.
- [x] Enable the repository in the owner's CircleCI account and obtain a passing pipeline (seven CircleCI jobs passed on 2026-11-28).
- [ ] Deploy the FastAPI/PostgreSQL backend behind a trusted HTTPS endpoint reachable by the Android client; assistant inference is served by OpenRouter.
- [ ] Verify the debug APK on a physical Android device, then add protected release signing and artifact publication.


## 8. Governed engineering job ledger

**Objective:** establish a durable, tenant-isolated review boundary before any autonomous code execution is introduced.

- [x] Persist engineering proposals in PostgreSQL with forced tenant row-level security.
- [x] Hash canonical proposal content and verify the digest on read and decision.
- [x] Separate proposal permissions from owner/admin approval permissions.
- [x] Record one immutable human approval/rejection decision with a mandatory review note and transactional tenant audit.
- [x] Add a standalone, non-API Docker validation runner with digest-pinned images, no network, read-only rootfs, bounded tmpfs workspace, CPU/memory/PID/time/output limits, and fixed operator-owned commands.
- [x] Add a tenant-isolated PostgreSQL dispatch queue, signed scheduler orchestration runtime, authenticated worker claim, and dedicated signed-result evidence collector; keep these services opt-in and outside the API execution path.
- [x] Add fail-closed expired-lease recovery: a claimed worker crash becomes an auditable infrastructure error and cannot replay the same attempt.
- [x] Enforce bounded queue lease renewal and terminal-only acknowledgement in both the PostgreSQL adapter and database trigger.
- [x] Verify the signed patch and normalized source-tree digest before Docker container creation; reject mismatched inputs before untrusted code executes.
- [x] Resolve proposal base refs to immutable GitHub commit SHAs, safely extract bounded archives, compute the worker-identical source-tree digest, and stage patch/snapshot artifacts by attempt ID on a private shared volume.
- [ ] Deploy the authenticated queue consumer and remote worker transport; transfer attempt artifacts to a disposable worker VM, renew leases during execution, and acknowledge only after signed evidence collection. Verify the runner on an isolated host before production use.
- [ ] Capture patch diffs, test output, dependency/security findings, and evidence references per job.
- [ ] Require explicit approval of the exact validated patch digest before any repository write.
- [ ] Create a pull request only; never push to a protected branch or auto-merge.

**Exit criteria:** a proposal cannot execute code or write a repository; approval is tenant-scoped, attributable, digest-bound, one-way, and auditable.


## 9. Deployment truth and live probing (updated 2026-12-01)

- `/health` reports the deployed commit (`RENDER_GIT_COMMIT`) so deployment lag is observable.
- `scripts/omnis_live_probe.py` (`make probe`) and the `live-probe` workflow check health, deployed commit vs. main, CORS preflight for the production frontend origin, CORS rejection of unlisted origins, and unauthenticated refusal. They report PASS/FAIL/SKIP with evidence and make no claim beyond what they observe. Manual `make probe` runs skip commit parity unless `OMNIS_EXPECTED_COMMIT` is supplied; merged PR #287 makes the workflow resolve the current `main` SHA even when manually dispatched from another branch.
- `render.yaml` no longer sets `OMNIS_CORS_ORIGINS` to an empty value; a Blueprint sync cannot blank the live allowlist.
- Fixed: the validation consumer runtime passed a public key to `public_key_bytes`, which would have crashed any correctly provisioned worker at startup.
- Test suite repaired against current code (migration 029 manifests, SECURITY DEFINER credential lookup, OpenRouter provider contract). The recorded suite result at the earlier validation commit was 441 passed, 65 skipped (skips require live PostgreSQL).
- Live CORS preflight was verified before the latest Render deployment on 2026-12-01 at `/v1/identity/me`: the production Vercel alias and retained preview alias returned HTTP 200 with exact `Access-Control-Allow-Origin` matches and required authorization/tenant headers; `https://not-allowed.invalid` returned HTTP 400 with no allow-origin header. A fresh post-deployment CORS probe remains pending; the browser execution service was concurrency-limited and the model container has no outbound DNS.
- **Render deployment parity verified:** approved deployment `dep-dc7jqk8m7kps739esa70` succeeded and is live from `main` commit `f6d422598f0756c559b6981358ca3e8ce41561f8` at 2026-12-01T21:35:51Z. A live `/health` request returned HTTP 200 and the exact same commit SHA, with `status: ok`, `sources_present: true`, `audit_chain_valid: true`, and `assistant_configured: true`. The evidence ledger reported `valid: true` and `checked: 0`; this does not establish a populated evidence history.
- **CircleCI:** all nine reported checks on `f6d422598f0756c559b6981358ca3e8ce41561f8` succeeded, including `omnis-worker-vm-acceptance`, catalog validation, platform tests, PostgreSQL migrations, Android, and security checks.
- **Vercel remains blocked:** the production deployment alias still points to READY deployment `dpl_7966q7eHRjhYrPKCTWbKCqeV3PUP` from commit `1660122075cd9e5504bb590e90e337d3575d8573`, not current `main`. Commit statuses report `build-rate-limit` for the Vercel projects; no new production deployment was triggered.
- **GitHub Actions remains unresolved:** no workflow runs were returned for deployed commit `f6d422598f0756c559b6981358ca3e8ce41561f8`. Previously inspected CI/security/hygiene attempts failed before executing steps (no runner assigned; zero steps), so those attempts do not constitute code-test failures.
- Still open: fresh post-deployment CORS and unauthenticated-audit probe; restore GitHub Actions runner availability; issue owner-authorized tenant credentials and complete authenticated end-to-end tenant acceptance; resolve Vercel's deployment rate limit and bring the production frontend to the intended `main` revision.
