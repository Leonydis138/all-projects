# OMNIS deployment on Vercel

This repository deploys OMNIS from the **repository root**. The root
`pyproject.toml` selects `merged.platform.omnis.api:app`; the root
`requirements.txt` delegates to the canonical platform dependency manifest.
Python is pinned to 3.12. Do not set the Vercel project root to
`merged/platform`: the application resolves source projects and maintained
web apps relative to the monorepo root.

## Vercel project settings

- Git repository: `Leonydis138/all-projects`
- Production branch: `main`
- Root directory: repository root (`.`). The existing `all-projects-merged2` Vercel project is currently configured with `merged/platform`; change that setting to `.` so the root entrypoint, dependency manifest, and included monorepo assets are visible to the build.
- Framework: Python / FastAPI (auto-detect)
- Build command: leave automatic
- Output directory: leave automatic
- Install command: leave automatic

The Vercel Python runtime serves the FastAPI ASGI application; do not start
Uvicorn as a custom build or start command. The Dockerfile remains the
self-hosted deployment path and is not the Vercel entrypoint.

## Runtime environment

Configure these values in Vercel Project Settings → Environment Variables.
Use encrypted/sensitive values for secrets and apply them only to the intended
environments.

| Variable | Required | Purpose |
| --- | --- | --- |
| `OMNIS_API_TOKEN` | Yes for legacy global routes | High-entropy shared bearer token for the legacy global API |
| `OMNIS_DATABASE_URL` | Yes for tenant identity and durable PostgreSQL | Dedicated non-owner runtime role DSN; require TLS with `sslmode=verify-full` |
| `OMNIS_API_KEY_PEPPER` | Yes for tenant credentials | Independent random secret, at least 32 characters |
| `OPENROUTER_API_KEY` | Yes for assistant inference | OpenRouter API key; store as a sensitive server-side environment variable |
| `OPENROUTER_MODEL` | Optional | Defaults to `openrouter/free`; model pricing and provider limits apply |
| `OPENROUTER_TIMEOUT_SECONDS` | Optional | Defaults to `120` |

Do not add `OMNIS_PROVISIONING_DATABASE_URL` to the long-lived Vercel runtime.
It is an owner-only connection used only for one-time tenant provisioning.
Never use the owner DSN as `OMNIS_DATABASE_URL`. Generate secrets outside Git
and never commit them to this repository.

The default local SQLite file is not durable across serverless instances.
Production tenant identity, evidence, audit, memberships, and credentials must
use PostgreSQL. Do not treat a healthy function response as proof that tenant
storage is configured.

## Database readiness gate

The OMNIS Neon project currently needs its schema and runtime role configured.
Before issuing any tenant credentials:

1. Confirm the intended Neon project, production branch, and database.
2. Apply migrations `001` through `028` in numeric order using a database-owner
   or migration role. Migration `004` contains `CREATE INDEX CONCURRENTLY` and
   must be run outside an explicit transaction.
3. Create a dedicated non-owner runtime role and apply the least-privilege
   grants documented in `migrations/README.md`.
4. Set `OMNIS_DATABASE_URL` to that runtime role's TLS-verified DSN.
5. Set an independent `OMNIS_API_KEY_PEPPER` in Vercel.
6. Run `python -m omnis.provision_identity` once from a trusted environment
   using `OMNIS_PROVISIONING_DATABASE_URL` and the same pepper. The command
   prints the tenant UUID and bearer token once after commit. Store both in a
   secret manager immediately; never put the raw token in a deployment log,
   source file, or browser storage.
7. Verify `GET /health` and then `GET /v1/identity/me` using
   `Authorization: Bearer <tenant-token>` and
   `X-OMNIS-Tenant: <tenant-uuid>`.

Provisioning creates a new tenant. First inspect the database for an existing
tenant that should be retained; do not run provisioning repeatedly to obtain
a replacement token. If a token is lost, issue a new credential and revoke the
old credential through the authenticated tenant administration API.

## Vercel runtime constraints

- Vercel Functions are request-driven. Do not rely on process memory, local
  SQLite, or a continuously running background worker for durable state.
- Assistant inference calls OpenRouter over HTTPS from the server-side function. Keep `OPENROUTER_API_KEY` out of browser code and source control; the free router is rate-limited and may return provider/model availability errors.
- Validation workers, scheduler loops, and other long-running processes must
  remain separate worker deployments; this API deployment is not itself a
  continuously running worker.
- The app's optional source-fetch feature remains disabled unless its allowlist
  and Ed25519 signing key are configured.
- Configure CORS narrowly if a separate frontend origin calls this API. If the
  OMNIS console is served from this same API origin, same-origin requests do not
  require cross-origin access.

## Deployment verification

After Vercel project creation and the first deployment:

- Confirm the deployment is Ready and the production domain is assigned.
- Request `/health`; inspect function logs for import or dependency failures.
- Confirm the runtime can reach PostgreSQL and the database migrations are
  present before provisioning.
- Verify the owner identity through `/v1/identity/me`.
- Test tenant isolation with two separate tenant credentials and UUID headers.
- Confirm that invalid, expired, revoked, and cross-tenant credentials fail closed.

Vercel's GitHub integration reports an existing `all-projects-merged2` project
with root directory `merged/platform` and an earlier preview marked Ready. Use
that project rather than creating a duplicate. Change its Root Directory to
`.` (repository root) so the new root-level entrypoint, dependency manifest,
and monorepo assets are used. The connected Vercel management API did not expose
that project, and a separate project-creation attempt returned HTTP 403. The
integration blocked subsequent preview builds with its Hobby-plan daily
 deployment limit (more than 100 deployments; retry after 24 hours). The current
branch has therefore not been runtime-verified. The `includeFiles` value is a
single schema-compliant glob under the 256-character limit; the next permitted
build must confirm glob expansion and import resolution.
