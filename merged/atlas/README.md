# Atlas source integration

## Imported source

- Upstream: https://github.com/brandedglamory/Atlas
- Upstream default branch: `main`
- Pinned upstream commit: `1f5e03ec84507be15897c08b28ad8eeb44839f18`
- Local source path: `sources/Atlas`
- Import method: Git submodule, preserving Atlas as an independently versioned repository and retaining its complete upstream Git history.

Initialize or update the source checkout with:

```sh
git submodule update --init --recursive
```

To inspect the exact imported revision:

```sh
git -C sources/Atlas rev-parse HEAD
```

## Project scope

Atlas describes itself as a Global Intelligence & Systems Command Platform. Its source includes a Bun/TypeScript application, PostgreSQL persistence and migrations, a monitoring worker for USGS and NASA EONET data, a Cloudflare gateway/worker, a J.A.R.V.I.S. command interface, and a read-only React Native / Expo companion.

Read `sources/Atlas/README.md` for upstream installation, configuration, migration, test, and security guidance.

## Integration boundary

This change imports source only. It does not copy Atlas runtime files into OMNIS, alter OMNIS API contracts, connect either application to the other's database, provision infrastructure, or enable any worker, scheduled job, credential, or deployment.

Any future runtime integration must be implemented through explicit, versioned API contracts and separately reviewed adapters. Keep Atlas's `DATABASE_URL`, authentication/session model, migrations, provider credentials, and deployment lifecycle isolated until an approved architecture and staging validation exist.

## Release and production restrictions

The upstream README explicitly states that the current Atlas branch is recovered/review-hardened source, is not the source currently running in production, and is not approved for deployment. It also says not to connect this branch to a production database before a separate staging environment, restorable backup, migration review, and deployment plan are approved.

Accordingly, this import is for source preservation and engineering review only. It does not authorize production deployment, database migrations, DNS or traffic changes, Cloudflare resource creation, or changes to the live Railway Function. The upstream README also notes that its staged Railway source patch is not approved to commit until a verified release artifact exists.

## Review gates

Before enabling any Atlas component:

1. Review the full upstream source and its dependency/security findings.
2. Reproduce the documented Bun 1.4.4 / Node.js 22 / PostgreSQL 16 test environment.
3. Validate the application, worker, Cloudflare gateway, and mobile API contracts independently.
4. Establish isolated staging, backup/restore evidence, migration ownership, and least-privilege runtime credentials.
5. Complete security, privacy/POPIA, and production-equivalence reviews.
6. Propose any OMNIS-facing API adapter as a separate change with contract tests and explicit acceptance evidence.

The submodule pin is intentionally immutable in this integration change. Upstream updates should be reviewed as deliberate submodule pointer changes.
