# OMNIS production deployment topology

## Canonical OMNIS platform

The production OMNIS Control Plane is the FastAPI application in `merged/platform`, deployed on Render as `omnis-api-p51m`.

- Repository: `Leonydis138/all-projects`
- Branch: `main`
- Root directory: `merged/platform`
- Start command: `uvicorn omnis.api:app --host 0.0.0.0 --port $PORT`
- Production URL: `https://omnis-api-p51m.onrender.com`
- Operator console: `/`, served by `merged/platform/omnis/static/console.html`
- Health: `/health`
- API schema: `/openapi.json`

This same-origin Render deployment is the canonical OMNIS platform and operator console. It does not depend on Vercel. The console and API are served from the same origin, so the core console does not require cross-origin configuration.

The Render service is currently on the free plan. It is suitable for the current live deployment and smoke checks, but it is not evidence of high availability, non-sleeping background execution, durable worker storage, or a production SLA. The scheduler, queue consumer, artifact transfer, result collector, CircleCI credential exchange and per-attempt worker are separate processes and must not be placed in the general API process.

## Optional Vercel tenant client

The Vercel team project named `all-projects` is a separate Vite tenant-assistant client, not the OMNIS Control Plane:

- Repository: `Leonydis138/all-projects`
- App directory: `apps/web/omnigpt-web`
- Package name: `omnigpt`
- Framework: Vite
- Current production deployment: `dpl_6EstA2LJgwRB5h9sZ2actQa42LDW`
- Current production aliases include `all-projects-gamma-two.vercel.app`
- Its UI identifies itself as “OmniGPT Assistant” and offers a tenant connection to the OMNIS API.

This client is optional. Do not describe its deployment as the OMNIS Control Plane being deployed, and do not change its root directory to the repository root or `merged/platform`: that would build the wrong application. The canonical OMNIS operator UI remains the Render-served console at `https://omnis-api-p51m.onrender.com/`.

The Vercel client calls the OMNIS API over HTTPS using a tenant UUID and tenant-bound credential. Its credential is held in browser memory only. Never put database DSNs, owner credentials, OpenRouter keys, CircleCI tokens, worker signing keys, or other server secrets in `VITE_*` variables. If the separate Vercel origin is used, allow only that exact origin in the API CORS configuration.

At the latest verification on 2026-12-12, the Vercel production deployment was READY on commit `1459ba6`. The later OMNIS backend changes in commit `9ab45a5` and the subsequent documentation commit do not change the Vite client source. Vercel deployment checks have also reported the account's daily deployment quota limit; do not bypass it or treat a blocked redeployment as a code failure.

## Production verification

For the canonical OMNIS platform:

1. Verify `GET /` returns the OMNIS Control Plane.
2. Verify `GET /health` reports the deployed commit and ledger integrity.
3. Verify `GET /openapi.json` does not expose internal worker routes from the general API.
4. Verify protected identity and audit routes reject unauthenticated requests.
5. Verify tenant isolation using separate tenant credentials before declaring authenticated E2E acceptance.
6. Verify the dedicated scheduler, queue, artifact, result, OIDC and per-attempt worker services independently before enabling any dispatch flags.

The live health response currently reports zero evidence rows checked. A healthy response proves API process and configured integrity checks only; it does not prove tenant workflows, model reachability, or end-to-end worker execution.
