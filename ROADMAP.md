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

- Vercel deployment checks are currently blocked by the account-level deployment quota (`api-deployments-free-per-day`); the Vercel API returned HTTP 402 and a 24-hour retry window on 2026-12-12. The last READY Vercel deployment is the optional tenant client on commit `1459ba6`, behind current `main` (`17fa1de`). The intervening changes are OMNIS API, CircleCI worker, and documentation changes; the Vite client source did not change. Do not bypass the daily quota; redeploy the optional client only if its own source changes after the quota resets or the account plan changes.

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
- [x] Implement the API-triggered CircleCI one-attempt machine workflow and runtime: V3 OIDC exchange, attempt-only claim, digest-verified artifact download, fixed digest-pinned Docker execution, signed result submission, and explicit CircleCI credit acknowledgement. This is code-complete but not yet enabled or live-accepted.
- [ ] Provision the `omnis-validation-worker` CircleCI context and isolated credential-exchange, attempt-claim, artifact-transfer, and result-collector services; then run a live attempt and verify collector receipt, failure recovery, cancellation, and teardown.
- [ ] Deploy the authenticated queue consumer and remote worker transport; transfer attempt artifacts to a disposable worker VM, renew leases during execution, and acknowledge only after signed evidence collection. Verify the runner on an isolated host before production use.
- [ ] Capture patch diffs, test output, dependency/security findings, and evidence references per job.
- [ ] Require explicit approval of the exact validated patch digest before any repository write.
- [ ] Create a pull request only; never push to a protected branch or auto-merge.

**Exit criteria:** a proposal cannot execute code or write a repository; approval is tenant-scoped, attributable, digest-bound, one-way, and auditable.


## 9. Deployment truth and live probing (updated 2026-12-12)

- `/health` reports the deployed commit (`RENDER_GIT_COMMIT`) so deployment lag is observable.
- `scripts/omnis_live_probe.py` (`make probe`) and the `live-probe` workflow check health, deployed commit vs. main, CORS preflight for the production frontend origin, CORS rejection of unlisted origins, and unauthenticated refusal. They report PASS/FAIL/SKIP with evidence and make no claim beyond what they observe. Manual `make probe` runs skip commit parity unless `OMNIS_EXPECTED_COMMIT` is supplied; merged PR #287 makes the workflow resolve the current `main` SHA even when manually dispatched from another branch.
- `render.yaml` no longer sets `OMNIS_CORS_ORIGINS` to an empty value; a Blueprint sync cannot blank the live allowlist.
- **Render API live state (verified 2026-12-12):** service `omnis-api-p51m` (`srv-dc6hmelg1s2s73cjssj0`) is live on the free plan in Frankfurt, root directory `merged/platform`, branch `main`, one instance, with auto-deploy enabled. Latest live deploy `dep-dcennrou01pc73dg4th0` runs commit `9ab45a53e77c305fe27726d1929186537afa1992` (PR #456). Render build and deployment completed successfully. Live `/health` returned `status: ok`, the exact deployed commit, `sources_present: true`, `audit_chain_valid: true`, `evidence_ledger.valid: true`, `evidence_ledger.checked: 0`, and `assistant_configured: true`. Live OpenAPI exposes 49 routes and no worker claim, worker result, CircleCI credential/claim, artifact-transfer, or `/v1/attempts/` endpoints. Unauthenticated `/v1/identity/me` and `/v1/audit` each return HTTP 401. This proves API startup, route isolation, unauthenticated refusal and ledger integrity, not authenticated tenant E2E acceptance; zero evidence rows were checked.
- **Production API smoke checks (2026-12-12):** unauthenticated `GET /v1/audit` and `GET /v1/identity/me` each returned HTTP 401; `GET /openapi.json` returned HTTP 200 after the `9fbff63` deployment. This confirms unauthenticated refusal for those two routes, not authenticated tenant isolation or end-to-end execution.
- **Neon production migrations 038–042:** migrations 038–041 remain applied. Migration 040 created five dedicated LOGIN identities; migration 041 added the sixth, `omnis_validation_dispatch_claim_login`, limited to its dispatch-claim capability. Migration 042 is prepared but not yet applied. It adds a seventh function-only LOGIN identity, `omnis_validation_circleci_exchange_login`, persists the scheduler principal on each CircleCI dispatch, tightens forced RLS to that principal, and grants the exchange service EXECUTE only on two narrow SECURITY DEFINER scope/authorization lookup functions. It grants no direct tenant-table privileges. Production CircleCI dispatch rows were verified empty before this migration was prepared. All runtime passwords remain unset and no worker DSNs are installed. The privileged `neondb_owner` role is not used by any worker runtime.
- **Vercel tenant client (optional; not the OMNIS Control Plane):** the Vercel project `all-projects` is a Vite client built from `apps/web/omnigpt-web` (package `omnigpt`) and displays “OmniGPT Assistant” with a tenant connection flow. It is not the canonical OMNIS operator console. The original OMNIS Control Plane is served from Render at `https://omnis-api-p51m.onrender.com/` by `merged/platform/omnis/static/console.html`. Vercel's current READY deployment `dpl_6EstA2LJgwRB5h9sZ2actQa42LDW` is on commit `1459ba6`; later main commits changed the API and documentation, not this Vite client. The Vercel client is optional and its deployment must not be counted as OMNIS Control Plane acceptance.
- **CircleCI acceptance gates:** `omnis-worker-vm-acceptance`, `omnis-digitalocean-worker-acceptance`, and `omnis-validation-attempt` are opt-in workflows. Their success status on ordinary PR/push commits is not proof that the jobs executed: each workflow requires an API trigger plus explicit run/cost parameters. No acceptance artifact was retrieved for a live worker run, and the DigitalOcean droplet inventory remains empty. Do not count these status contexts as operational acceptance until the workflow execution and signed evidence artifacts are verified. The non-opt-in `platform-tests`, `catalog-validation`, `omnis-command-security`, and `postgres-migrations` CircleCI checks did pass for the worker implementation PR.
- **CircleCI scheduler integration (merged but disabled):** PR #445 adds the opt-in `CircleCIPipelineDispatchPublisher`, which persists the CircleCI dispatch, marks the parent attempt published before the external trigger, and avoids also publishing to the generic queue. It also adds the attempt-only claim route `/v1/internal/validation/circleci/dispatch/claim`, backed by the narrow migration-039 function. The runtime requires explicit feature flags, pinned CircleCI project/definition/ref settings, a complete artifact uploader, the dedicated `omnis_validation_worker_claim_login` DSN, and `OMNIS_VALIDATION_SCHEDULER_CIRCLECI_MACHINE_COST_ACK=I_CONFIRMED_CIRCLECI_FREE_CREDITS`. None of those runtime settings are present in the Render service; the feature remains disabled.
- **CircleCI credential exchange and worker execution are implemented but not enabled:** PR #450 added the fail-closed OIDC V3 verifier and attempt authorizer; PR #456 moved the credential exchange, attempt claim, result collector, and artifact transfer into separate ASGI service entry points, removing those routes from the general API; PR #459 added the API-triggered one-attempt machine job and worker runtime, including V3 OIDC exchange, signed-manifest verification before artifact download, digest-verified artifacts, fixed Docker policy execution, signed result submission, and collector-receipt validation; PR #460 added a Docker-daemon preflight before consuming the one-time claim. The scheduler requires the explicit CircleCI machine-credit acknowledgement. These components remain disabled because the CircleCI context, pinned organization/project configuration, service-specific database credentials, signing keys, artifact storage, and separate exchange/claim/result/artifact services are not provisioned. Migration 042 adds immutable principal ownership to each CircleCI dispatch and a narrow database resolver that maps the verified attempt/project/definition/worker tuple to the active tenant principal. This supports multiple OMNIS tenants sharing the same pinned CircleCI project; multi-project OIDC trust remains separately pinned. No dedicated scheduler, queue consumer, artifact service, or per-attempt worker service exists in Render; no DigitalOcean droplet or paid worker VM was created.
- **Worker acceptance remains unproven:** CircleCI platform, PostgreSQL migration, and command-security checks passed on PRs #441, #442, and #445. The CircleCI worker-VM acceptance workflow remains API-triggered and default-disabled behind a separate free-credit acknowledgement. A green conditional job status may be a skipped job; it is not worker acceptance without a real pipeline/job artifact packet, signed result, and teardown evidence. Do not trigger it until machine eligibility and remaining free credits are independently confirmed.
- **GitHub Actions remains unresolved:** repository hygiene, CI, and security workflow reruns continue to fail before any job steps execute; job payloads contain no step records or downloadable logs. CircleCI checks are green, but GitHub Actions runner dispatch and repository Actions infrastructure still require diagnosis. This does not establish an application-code failure.
- Still open: provision passwords and isolated DSNs for the seven LOGIN roles in the correct dedicated service boundaries; obtain and pin CircleCI organization/project identifiers and read/trigger credentials; configure the OIDC exchange and scheduler publisher without placing worker secrets on the general API process; provision scheduler, queue-consumer, artifact, and per-attempt worker services only after plan/cost approval; provision the CircleCI worker context and service credentials; execute a live one-attempt run; add and verify cancellation/reaper reconciliation and teardown; verify the exact CORS allowlist only if the optional Vercel tenant client is used (the canonical Render console is same-origin); complete authenticated multi-tenant acceptance using the new persisted CircleCI principal resolver; perform a PostgreSQL recovery exercise; redeploy the optional Vercel tenant client after the quota resets only if its own frontend source changes; and resolve GitHub Actions runner infrastructure.


### Production-readiness recheck (2026-12-13)

- **Render API deployment:** deployment `dep-dceskhvinr9s7385l520` built and deployed successfully from main commit `fdc48f091284fdd61394f3a1556511d73a31c0be` at 2026-12-12 22:29:21 UTC. Render's event history records successful build and deploy completion. The service logs show repeated `GET /health` responses with HTTP 200 after deployment. This confirms API process health only; the service remains a single-instance free-plan API web service, not the scheduler, queue consumer, credential exchange, artifact service, or worker host.
- **CircleCI:** the latest main commit has successful non-opt-in `platform-tests`, `postgres-migrations`, and `omnis-command-security` statuses. The worker VM and DigitalOcean acceptance status contexts are green on the commit, but the actual acceptance jobs and downloadable evidence packets have not been independently verified. The CircleCI configuration gates these workflows to API-triggered runs and explicit run/cost parameters; ordinary push status contexts are not proof of execution.
- **GitHub Actions remains blocked:** the three push runs for this main commit completed with failure: Repository Security `49034376247`, CI `49034375986`, and Repository hygiene `49034375969`. Their failed jobs returned empty step lists and the corresponding job-log retrievals returned missing-log-blob errors. The failures therefore still do not identify an application command or test failure. Earlier direct job records from the same incident family showed `runner_id: 0`, empty runner names and requested `ubuntu-latest`, consistent with failure before runner assignment; the underlying GitHub account/repository runner eligibility cause remains unconfirmed.
- **Vercel deployment reconciliation:** authenticated Vercel records show the `all-projects` project has a successful `READY` production deployment for main commit `fdc48f091284fdd61394f3a1556511d73a31c0be` (`dpl_4JdoxsRSBHjE8513hXksxry64cgz`), with production aliases attached. The PR #468 preview deployment is also `READY` (`dpl_Gs8nRdrh9LbqWNjthdmUNUqGLJCS`); its Vite build completed successfully. The authenticated `omnis-team` scope currently lists one project (`all-projects`), while GitHub's combined status still reports `Account is blocked` for 12 Vercel contexts, including `Vercel – all-projects`. The provider records and GitHub status checks therefore disagree; the remaining 11 contexts are not mapped to projects in this authenticated team scope and may be stale or belong to other scopes. Treat the verified `all-projects` deployment as deployed, but do not infer that every monorepo app is deployed or that this optional Vite tenant client is the canonical OMNIS console.
- **Governance:** main currently has no branch protection or required status checks. This is an outstanding release-control weakness. Do not merge around failing CI; establish a tested required-check policy only after the actual check names and runner availability are confirmed.
- **Stale evidence PR:** PR #447 is documentation-only and Sourcery-approved, but its head is six commits ahead and 91 commits behind current main, with a diverged comparison and no mergeability. Do not merge that stale branch. Its relevant runner evidence is superseded by this refreshed entry.
- **Still not production-ready for worker execution:** migration 042 remains unapplied to production; dedicated runtime identities/DSNs and signing keys are not provisioned; no worker-plane services are deployed; no authenticated multi-tenant end-to-end acceptance, remote VM isolation evidence, recovery drill, or verified worker teardown packet exists. Production worker execution must remain disabled.
