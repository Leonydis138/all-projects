# ATLAS ↔ OMNIS Integration

## Decision and scope

ATLAS is integrated into the all-projects monorepo as a **pinned Git submodule**, not copied into OMNIS' Python runtime. The upstream source remains independently versioned at https://github.com/brandedglamory/Atlas. This preserves source provenance and avoids rewriting or overwriting either project.

- OMNIS remains the primary platform, tenant control plane, governance layer and system of record.
- ATLAS remains a separately deployable Bun/TypeScript intelligence service with its own PostgreSQL schema and mobile companion.
- The submodule is pinned to upstream commit `1f5e03ec84507be15897c08b28ad8eeb44839f18` (upstream `main` as inspected for this integration).
- The exact upstream source is available under `integrations/atlas/` after `git submodule update --init --recursive integrations/atlas`.

## Why the boundary is deliberate

The projects do not currently share a compatible runtime or identity/data model:

- OMNIS is a Python/FastAPI platform with tenant-scoped PostgreSQL, forced RLS, COVENANT governance, append-only evidence/audit and isolated validation-worker boundaries.
- ATLAS is a Bun/TypeScript application using the `postgres` driver and its own migrations, user/session cookies and application tables.
- ATLAS' README explicitly states that the inspected branch is not the source currently running in production and is not approved for deployment.
- The inspected ATLAS repository does not contain a LICENSE file. This integration therefore links the upstream repository without copying its source into OMNIS. Obtain and review an explicit licence before vendoring, modifying, redistributing or incorporating ATLAS code into OMNIS deliverables.

## Security and deployment constraints

1. Do not point ATLAS at the OMNIS production database or reuse OMNIS database credentials.
2. Do not merge ATLAS migrations into OMNIS migration sequence. Keep an isolated ATLAS database and dedicated least-privilege runtime/migration identities.
3. Do not reuse ATLAS browser sessions as OMNIS tenant credentials, or weaken OMNIS authentication/RLS to make the systems appear unified.
4. Do not expose ATLAS authenticated analyst routes through OMNIS until a reviewed service-to-service identity exchange, tenant mapping, authorization policy, audit attribution and revocation design exist.
5. Treat ATLAS' own staging and production readiness gates as authoritative. The upstream README requires isolated staging, restorable backup, migration review, production-equivalent build and external provider verification before deployment.
6. Do not deploy, migrate databases, change DNS/Cloudflare, switch traffic or provision paid resources as part of this source integration.

## Planned integration sequence

- [x] Preserve ATLAS as a pinned upstream dependency in the monorepo.
- [x] Record architecture, provenance and security boundaries.
- [ ] Obtain an explicit upstream licence and confirm redistribution/integration rights. The repository currently has no LICENSE file and its README explicitly says this branch is not production-approved.
- [x] Add a read-only OMNIS catalog entry and authenticated metadata/status endpoint. It reports unconfigured or configured-but-unverified; it does not claim reachability.
- [ ] Define a tenant-aware service-to-service contract using short-lived scoped credentials, explicit tenant mapping, request IDs and revocation.
- [ ] Map ATLAS source observations into OMNIS evidence only through a reviewed provenance adapter; preserve source URL, fetch time, content digest, provider identity and verification status.
- [ ] Add contract tests for authentication failure, tenant isolation, audit attribution, timeout, provider outage and partial source availability.
- [ ] Run ATLAS' own tests and staging migration workflow against a disposable isolated database; do not use production data.
- [ ] Complete security review, backup/restore rehearsal and release approval before any production connection or traffic switch.

## Upstream verification snapshot

- Repository: https://github.com/brandedglamory/Atlas
- Branch: `main`
- Pinned commit: `1f5e03ec84507be15897c08b28ad8eeb44839f18`
- Runtime: Bun 1.4.4; entry point `src/index.ts`; PostgreSQL driver `postgres`.
- Tests documented upstream: `npm test` (Node.js 22) and `bun test cloudflare/worker.test.mjs`.
- Mobile companion: React Native/Expo under `apps/mobile`; authenticated native workflows remain gated pending a reviewed native session exchange.

The first OMNIS adapter is metadata-only: set `ATLAS_PUBLIC_URL` to a bare HTTPS origin to expose its configured state through authenticated `GET /v1/integrations/atlas/status`. A configured origin is not probed and does not imply reachability or authenticated access. No ATLAS session cookies, bootstrap secret, or database credentials are accepted by OMNIS.\n\nThis document records source integration and a read-only configuration adapter only. It does not assert that ATLAS has been deployed, tested inside OMNIS, authenticated through OMNIS, or accepted for production.
