# Contributing

## Before changing a project
1. Read [PROJECT_CATALOG.md](PROJECT_CATALOG.md); confirm owner, lifecycle and canonical path.
2. Work in the canonical path, not an imported copy under `merged/sources/`, unless the change is specifically archival.
3. Verify runtime version, lockfile, setup, test and build commands. Missing commands are blockers; do not guess.
4. Include tests and update the catalog when supported commands or lifecycle change.

## Local setup
Use the project's checked-in lockfile and runtime version. Examples only when the relevant files exist:
- Node: `npm ci`, then declared `npm test` and `npm run build` scripts.
- Python: create a virtual environment, install pinned requirements, then run documented pytest commands.
- Android: use the checked-in Gradle wrapper and declared tasks.

## Secrets and environment
- Never commit API keys, passwords, private keys, database URLs, access tokens, production data or populated local environment files.
- Commit safe placeholder examples only; describe each variable and provision real values in a secret manager.
- Use GitHub Actions secrets or deployment-provider secret stores. Never print secrets in CI.
- Rotate accidentally committed credentials; deleting them from the latest commit is insufficient.
- Keep tenant and provisioning credentials separate. Never use a provisioning DSN as a runtime DSN.

## Pull requests
State canonical path, owner, lifecycle impact, risk, exact test/build commands and results, migrations and deployment changes. Destructive cleanup requires owner review and exact path lists.

## License metadata
The repository root has a project-level license. Independently distributed projects must declare an SPDX identifier and preserve third-party notices. Do not infer a subproject license for imported/external code. Missing or empty license files require owner/legal review before release.
