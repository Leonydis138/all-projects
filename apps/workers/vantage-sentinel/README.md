# Vantage Sentinel Worker

Source restoration of the deployed `vantage-sentinel` Worker, recovered from its
Cloudflare source map and placed under version control. The checked-in source is
the deployment source of truth; the deployed Worker is not changed by CI.

## Layout

- `src/worker.js` — HTTP routes, cron entry point, and operator-token gate.
- `src/dashboard.js` — self-contained operator console.
- `src/briefing.js` — API-envelope normalisation used by the dashboard.
- `src/collect.js` — signal collection, D1 persistence, and briefing generation.
- `src/logic.js` — pure health and briefing validation logic.
- `migrations/0001_sentinel.sql` — idempotent creation of Sentinel-owned D1 tables.

## Configuration

`wrangler.jsonc` records the non-secret production bindings and the existing
15-minute cron schedule. The following values must be configured as Worker
secrets and must never be committed:

- `CLOUDFLARE_API_TOKEN`
- `GITHUB_TOKEN`
- `OPENAI_API_KEY`
- `SENTINEL_ADMIN_TOKEN`

The operator token remains mandatory for `POST /api/refresh`. Read-only
health, status, briefing, and snapshot routes remain separate from that
privileged operation.

## Local validation

Requires Node.js 22.12 or newer. The build pins Wrangler 4.169.1:

```sh
npm test
npm run check
```

## D1 migration

The production D1 database is `vantage-data`. Apply the migration explicitly
with Wrangler before deploying a new environment:

```sh
npx --yes wrangler@4.169.1 d1 migrations apply vantage-data --remote --config wrangler.jsonc
```

Do not apply migrations to production from a pull-request job.

## Deployment

Deployment is intentionally not part of CI. After review and successful
CircleCI acceptance, configure the four secrets in the target Worker and use
the approved release process:

```sh
npx --yes wrangler@4.169.1 deploy --config wrangler.jsonc
```

The current production Worker and its secrets are not modified by this source
restoration pull request.
