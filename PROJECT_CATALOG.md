# Project catalog and canonical-path register

**Repository:** `Leonydis138/all-projects`  
**Register baseline:** 2026-12-01, Git tree `d9f0c96f50073e73d5a47d5e738eca87573ea655`  
**Steward:** Juan-Louw Greyling (provisional repository steward; individual project ownership must be confirmed)  
**Rule:** `apps/` is the maintained application namespace. `merged/sources/` is an import/archive namespace, not a second active source of truth. Do not delete or relocate imported trees until the owner records a disposition.

## Lifecycle definitions

- **active** — currently deployed, used, or receiving planned engineering work.
- **maintenance** — retained and supported, but no active feature development.
- **prototype** — exploratory; not production-supported.
- **review-required** — lifecycle, ownership, or canonical source is not yet confirmed.
- **archived** — intentionally retained without active support.

## Application register

All entries below have a provisional owner of **Juan-Louw Greyling (repository steward)**. This is not evidence that a separate technical owner has accepted responsibility. Every row remains **review-required** until its owner confirms lifecycle, supported commands, and setup/test evidence.

| Project | Canonical path | Lifecycle | Setup / test / build commands |
|---|---|---|---|
| ChatGPT Android OS | `apps/mobile/chatgpt-android-os` | review-required | Not certified; Android Gradle wrapper and module tasks must be verified |
| OmniGPT Mobile | `apps/mobile/omnigpt-mobile` | review-required | Not certified; inspect Expo package scripts and lockfile |
| Synapse OS | `apps/mobile/synapse-os` | review-required | Not certified; verify Gradle wrapper, SDK and task set |
| Jacobs Bay Site | `apps/sites/jacobsbay-site` | review-required | Not certified; identify WordPress/static build and deployment procedure |
| Portfolio | `apps/sites/portfolio` | review-required | Not certified; inspect framework manifest and scripts |
| CodeEvolve AI | `apps/web/codeevolve-ai` | review-required | Not certified; replace mock research/AI and unsafe rewrites before production connection |
| Hybrid SAT Solver Portal | `apps/web/hybrid-sat-solver-portal` | review-required | Not certified; inspect framework manifest and scripts |
| Neural Sovereign | `apps/web/neural-sovereign` | review-required | Not certified; inspect framework manifest and scripts |
| OmniGPT Web | `apps/web/omnigpt-web` | review-required | Not certified; inspect framework manifest and scripts |
| OMNIS Command | `apps/web/omnis-command` | active | Static HTML/JS; API smoke test requires deployed OMNIS API and configured tenant credentials |
| Project Genesis | `apps/web/project-genesis` | review-required | Not certified; inspect framework manifest and scripts |
| Quantum Flow OS | `apps/web/quantum-flow-os` | review-required | Not certified; inspect framework manifest, scripts and generated coverage disposition |
| SA Threads | `apps/web/sa-threads` | review-required | Not certified; inspect framework manifest and scripts |
| Site Mirror Studio | `apps/web/site-mirror-studio` | review-required | Not certified; archive ZIPs and nested project copies require owner disposition |
| TITAN Omega | `apps/web/titan-omega` | review-required | Not certified; inspect framework manifest and scripts |
| Vantage ARS | `apps/web/vantage-ars` | review-required | Not certified; inspect framework manifest and scripts |
| Vantage Sentinel | `apps/workers/vantage-sentinel` | review-required | Not certified; inspect worker runtime, lockfile and test command |

## Duplicate and historical source policy

The Git tree comparison found **4,334 matching file paths** between `apps/` and `merged/sources/apps/`: **4,271 have identical Git blob hashes and 63 differ**. Divergent project roots are `apps/mobile/synapse-os`, `apps/web/codeevolve-ai`, `apps/web/neural-sovereign`, `apps/web/omnigpt-web`, `apps/web/project-genesis`, `apps/web/quantum-flow-os`, `apps/web/site-mirror-studio`, and `apps/web/vantage-ars`. Identical blobs are strong evidence of duplication; the 63 differing blobs require a three-way comparison before consolidation. This comparison does not establish which copy is newer or canonical.

Canonical rule for project names represented in both namespaces:

1. `apps/<surface>/<project>/` is the proposed canonical location for the maintained project.
2. `merged/sources/<matching-import-path>/` is historical/imported material pending owner comparison.
3. Compare Git blob hashes, manifests, recent commits, deployment configuration, and unique files before consolidation.
4. Record `retain-archive`, `merge-into-canonical`, or `delete-approved` with reviewer and evidence before changing either tree.
5. Never remove a database, ZIP, binary, generated report, or asset merely because its extension or size looks unusual.

The current scan found the following review candidates:

| Path | Finding | Required decision |
|---|---|---|
| `apps/web/quantum-flow-os/cloudflared` | 39.2 MB binary | Confirm whether required runtime binary; otherwise replace with documented installer |
| `apps/web/quantum-flow-os/data/chat-real-data-ledger.json` | 10.5 MB data file | Confirm provenance, privacy classification and whether source data belongs in Git |
| `apps/web/quantum-flow-os/coverage/` | Committed coverage output | Confirm whether historical evidence is required; otherwise remove in a reviewed change and ignore |
| `apps/web/site-mirror-studio/**/*.zip` | Several committed archives, largest 31.0 MB | Identify canonical source archive and retain/move/delete only after owner review |
| `merged/sources/agent_experience.db` | Committed SQLite database | Establish data owner, contents, provenance and retention requirement before any removal |
| `apps/mobile/chatgpt-android-os/**` | Empty placeholder files observed | Confirm whether scaffold is intentionally incomplete |

This register is a baseline, not a claim that all 17 projects are production-ready. A project exits review-required only when its named owner, lifecycle, canonical path, license, reproducible setup, test and build commands, and successful clean-environment evidence are recorded.

## Machine-readable ownership and command metadata

`projects.json` is the authoritative machine-readable register. Each entry carries:

- `owner`: confirmed individual or team owner; `null` means no owner has accepted responsibility.
- `owner_status`: `unassigned` until an owner is explicitly recorded.
- `lifecycle`: `review-required` until the owner confirms active, maintenance, prototype, or archived status.
- `supported_commands`: exact repository catalog-dispatcher commands for install, test, and build. These are entry points, not a claim that every project has a test suite or a successful build.
- `validation`: the existing capability declaration (`available`, `structural`, `deferred`, or `none`) remains the source of truth for what CI can actually validate.

No owner or lifecycle state is inferred from the repository steward, directory name, deployment history, or the presence of a package manifest. Entries must remain `unassigned` / `review-required` until confirmed. The dispatcher may report a structural check or skip when a project has no executable suite; that must not be represented as a passing test.
