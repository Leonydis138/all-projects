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
- [x] Deploy the FastAPI/PostgreSQL backend behind a trusted HTTPS endpoint; the Render API is live and public HTTPS health/OpenAPI/unauthenticated-refusal smoke checks pass. Android-client reachability and authenticated tenant acceptance remain separate outstanding validations.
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
- [x] Implement the one-shot CircleCI pipeline trigger adapter, provider-specific attempt ledger, CircleCI OIDC V3 lineage verifier, PostgreSQL-backed attempt authorizer, and opt-in HTTPS credential-exchange router factory (PR #363 and the corresponding implementation commits); contract tests only.
- [ ] Integrate CircleCI triggering into the authoritative scheduler lifecycle and implement a dedicated one-attempt machine workflow that fetches only the staged artifacts, runs the fixed profile, submits signed results, and records verified teardown. Avoid a second competing queue-consumer path.
- [ ] Deploy the authenticated queue consumer and remote worker transport; transfer attempt artifacts to a disposable worker VM, renew leases during execution, and acknowledge only after signed evidence collection. Verify the runner on an isolated host before production use.
- [ ] Capture patch diffs, test output, dependency/security findings, and evidence references per job.
- [ ] Require explicit approval of the exact validated patch digest before any repository write.
- [ ] Create a pull request only; never push to a protected branch or auto-merge.

**Exit criteria:** a proposal cannot execute code or write a repository; approval is tenant-scoped, attributable, digest-bound, one-way, and auditable.


## 9. Deployment truth and live probing (updated 2026-12-12)

- `/health` reports the deployed commit (`RENDER_GIT_COMMIT`) so deployment lag is observable.
- `scripts/omnis_live_probe.py` (`make probe`) and the `live-probe` workflow check health, deployed commit vs. main, CORS preflight for the production frontend origin, CORS rejection of unlisted origins, and unauthenticated refusal. They report PASS/FAIL/SKIP with evidence and make no claim beyond what they observe. Manual `make probe` runs skip commit parity unless `OMNIS_EXPECTED_COMMIT` is supplied; merged PR #287 makes the workflow resolve the current `main` SHA even when manually dispatched from another branch.
- `render.yaml` no longer sets `OMNIS_CORS_ORIGINS` to an empty value; a Blueprint sync cannot blank the live allowlist.
- **Render API live state (2026-12-12):** service `omnis-api-p51m` (`srv-dc6hmelg1s2s73cjssj0`) is live on the free plan in Frankfurt, root directory `merged/platform`, branch `main`, one instance, with auto-deploy enabled. Latest live deploy `dep-dcek6mtbedkc73btju1g` runs current `main` commit `ee9d6a2cd3760afb60ff455709f7972ae194df4f` (PR #445). The live `/health` endpoint returned `status: ok`, `commit: ee9d6a2cd3760afb60ff455709f7972ae194df4f`, `sources_present: true`, `audit_chain_valid: true`, `evidence_ledger.valid: true`, `evidence_ledger.checked: 0`, and `assistant_configured: true`. This proves API health and commit parity only; zero evidence rows were checked.
- **Production API smoke checks (2026-12-12):** unauthenticated `GET /v1/audit` and `GET /v1/identity/me` each returned HTTP 401; `GET /openapi.json` returned HTTP 200 after the ee9d deployment. This confirms unauthenticated refusal for those two routes, not authenticated tenant isolation or end-to-end execution.
- **Neon production migrations 038 and 039:** both were applied transactionally to the `Omnis` production branch using the BYPASSRLS migration owner. Migration 038 created `omnis.validation_worker_credential_consumption` and `omnis.consume_validation_worker_credential(uuid,timestamptz)`; a live SQL smoke test accepted a fresh random token ID once and rejected its replay. Migration 039 created `omnis_validation_worker_claim` as a NOLOGIN, non-superuser, non-BYPASSRLS capability role and `omnis.claim_validation_dispatch_by_attempt(uuid,text)`. The capability role has EXECUTE on the two narrow functions and no direct SELECT/UPDATE access to dispatch or queue tables. No dedicated worker-claim LOGIN member or DSN has been provisioned; the only group member is the privileged `neondb_owner` account, which must not be used by the worker runtime. The claim route remains disabled.
- **Vercel frontend live state (2026-12-12):** the `omnis-team` Vite project `all-projects` has a READY production deployment `dpl_Cdcwn1Akfnm58E7ixa5EXT2C5VLP` from the same `ee9d` main commit. The deployed page identifies itself as OmniGPT Assistant and presents the OMNIS tenant connection flow. Its production `VITE_OMNIS_API_BASE_URL` is configured as the Render API URL. This is a frontend deployment check, not authenticated frontend-to-API acceptance. The older `Juan-louw's projects` FastAPI/Next.js projects are separate and remain blocked by their own Vercel account/deployment issues; do not confuse them with the `omnis-team` Vite deployment.
- **CircleCI scheduler integration (merged but disabled):** PR #445 adds the opt-in `CircleCIPipelineDispatchPublisher`, which persists the CircleCI dispatch, marks the parent attempt published before the external trigger, and avoids also publishing to the generic queue. It also adds the attempt-only claim route `/v1/internal/validation/circleci/dispatch/claim`, backed by the narrow migration-039 function. The runtime requires explicit feature flags, pinned CircleCI project/definition/ref settings, a complete artifact uploader, and a dedicated `omnis_validation_worker_claim_login` DSN. None of those runtime settings are present in the Render service; the feature remains disabled.
- **CircleCI credential exchange and worker runtime remain incomplete:** the opt-in OIDC credential-exchange router factory exists, but it is not mounted in production and still requires a trusted server-side tenant/principal scope resolver, pinned CircleCI OIDC V3 JWKS/provenance, signing keys, and read/trigger API credentials. No dedicated scheduler, queue consumer, artifact service, or per-attempt worker service exists in Render; the DigitalOcean droplet inventory previously returned zero droplets. No worker VM or paid cloud resource was created.
- **Worker acceptance remains unproven:** CircleCI platform, PostgreSQL migration, and command-security checks passed on PRs #441, #442, and #445. The CircleCI worker-VM acceptance workflow remains API-triggered and default-disabled behind a separate free-credit acknowledgement. A green conditional job status may be a skipped job; it is not worker acceptance without a real pipeline/job artifact packet, signed result, and teardown evidence. Do not trigger it until machine eligibility and remaining free credits are independently confirmed.
- **GitHub Actions remains unresolved:** repository hygiene, CI, and security workflow reruns continue to fail before any job steps execute; job payloads contain no step records or downloadable logs. CircleCI checks are green, but GitHub Actions runner dispatch and repository Actions infrastructure still require diagnosis. This does not establish an application-code failure.
- Still open: mount the OIDC credential-exchange route with a trusted tenant/principal resolver; provision a dedicated worker-claim LOGIN role and DSN; configure the scheduler runtime and CircleCI secrets; implement the per-attempt worker job, artifact download, signed result submission, lease/cancellation and teardown; verify production CORS against the deployed frontend origin and reject unlisted origins; complete authenticated multi-tenant acceptance; perform a PostgreSQL recovery exercise; and resolve GitHub Actions runner infrastructure.


### GitHub Actions runner recheck (2026-12-12)

- The three push-triggered workflow runs for production commit `ee9d6a2cd3760afb60ff455709f7972ae194df4f` were inspected through the Actions jobs and job-steps APIs: Repository hygiene run `48976408505`, CI run `48976408522`, and Repository Security run `48976408661`.
- The failed jobs returned empty step arrays (including hygiene job `150638781320`, CI platform job `150638781293`, and CodeQL Python job `150638781826`). Downloading their job logs returned a missing-log-blob response. The available evidence therefore does not identify a failing command, checkout error, runner label issue, or application test failure; it establishes only that no job steps/logs were available from those attempts.
- Failed jobs for all three runs were re-queued with the GitHub Actions rerun-failed-jobs operation. The immediate follow-up read showed all three runs in `queued` state. Their eventual completion and step-level results remain unverified; do not mark CI, hygiene, or security as passing until the reruns finish and actual steps execute.
- Workflow definitions use GitHub-hosted `ubuntu-latest` runners. No workflow configuration change was justified by the empty-step evidence, so no speculative runner or permission changes were made.


- **Rerun outcome:** the failed-job reruns completed and failed again. Latest-attempt job IDs included hygiene `150678751455`, CI platform `150678754612`, and CodeQL Python `150678764366`; all three again returned empty step arrays and missing log blobs. The same pattern was present across the other failed jobs in those reruns. This confirms the no-step/no-log symptom is reproducible, but still does not expose the runner's underlying reason.

- **Runner assignment detail:** direct GitHub Actions REST inspection of the rerun job records shows `runner_id: 0`, `runner_name: ""`, `runner_group_id: 0`, and `runner_group_name: ""`, while the requested label is `ubuntu-latest`. This is stronger evidence that the jobs failed before a runner was assigned; it is not a failing application step. The account/repository Actions runner provisioning or eligibility cause still requires GitHub-side diagnostics that are not exposed through the connected repository API.

- **Pull-request validation reproduced the same runner failure:** PR #447 runs `48989258473` (hygiene), `48989258430` (CI), and `48989258677` (security) also completed with failure before steps. Direct job collection records again show `runner_id: 0`, blank `runner_name`, empty `steps`, and requested `ubuntu-latest` on every failed job. Conditional downstream matrix jobs were skipped and are not passes. The PR remains open; no branch-protection or check bypass was attempted.

- **Acceptance status interpretation:** the checked-in `.circleci/config.yml` places `omnis-worker-vm-acceptance` behind all three conditions: API-triggered pipeline, `run_omnis_worker_vm_acceptance=true`, and the exact `I_CONFIRMED_CIRCLECI_FREE_CREDITS` enum. The DigitalOcean acceptance workflow is similarly API-only and requires the separate explicit spend enum. Ordinary push/PR pipelines therefore omit these workflows; their green commit status contexts are not evidence that a machine VM or DigitalOcean worker was provisioned or accepted. The two external CircleCI job pages could not be inspected because the connected browser fetch returned `login_required`; no live acceptance is claimed.

- **Live API recheck (2026-12-12):** the Render /health endpoint still returns status=ok on commit ee9d6a2cd3760afb60ff455709f7972ae194df4f; the evidence-ledger health result still reports checked=0. The deployed OpenAPI document contains 49 paths and no CircleCI, worker-result, or artifact-transfer paths, confirming those optional routers are not mounted in the current production process. This is consistent with the absence of their feature flags and dedicated credentials in the Render environment. The API remains healthy, but the worker execution plane is not deployed.
