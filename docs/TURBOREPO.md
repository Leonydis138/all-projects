# Turborepo

The repository root pins Turbotorepo **2.11.13** as a development dependency
(the supported baseline for Vercel CI is 2.11.7 or newer).

The initial npm workspace intentionally includes only `apps/web/vantage-ars`.
The rest of the repository contains independently managed applications,
Python services, Android projects, and imported source snapshots; they should
not be pulled into one JavaScript workspace until their package-manager and
build contracts have been standardized.

## Commands

Run from the repository root:

```bash
npm install
npm run turbo:version
npm run build
npm run test
npm run lint
npm run typecheck
```

The root scripts delegate to the Vantage-ARS workspace through Turbo. Turbo's
build cache is disabled for `build:ci` because the app's existing build script
also invokes database migrations; CI must not replay side-effecting migration
steps from a cached build result.

When additional applications are migrated, add only active package directories
to the root `workspaces` list and declare their task scripts before widening
the Turbo pipeline.
