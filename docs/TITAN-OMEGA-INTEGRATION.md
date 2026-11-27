# TITAN Ω integration into all-projects

## Decision

TITAN Ω is integrated as a maintained standalone static application at
`apps/web/titan-omega`, rather than merged into the OMNIS operator console or
rewritten into React. This preserves the upstream single-file desktop runtime,
its vanilla-JavaScript module boundaries, and its local-first behavior.

The original repository remains available at
https://github.com/Leonydis138/Titan. The imported runtime is
`apps/web/titan-omega/index.html`; upstream scaffolding, Replit configuration,
agent skills, and design assets are not copied into the monorepo runtime.

## What is integrated

- Root project catalog entry: `apps/web/titan-omega`.
- OMNIS catalog discovery entry, with no fabricated file/language metrics.
- OMNIS static route: `/sites/titan-omega/`.
- Source provenance and operating/security boundaries in the app README.
- Static integration tests for catalog registration, gateway mounting, and
  execution policy.

## Security adjustment

The upstream Code Editor used `new Function` in the application page. That
would execute arbitrary entered source in the same origin as the local TITAN
workspace, where it could access the page's browser storage. The integrated
copy keeps the editor and disables its Run action until a separately reviewed
isolated execution service exists. The terminal remains a virtual filesystem
and command simulator, not an operating-system shell.

The app's local AI, weather, presence, and system-monitor demonstrations remain
simulations. They are not represented as live OMNIS services.

## Data and identity

The current imported app persists its workspace locally in browser
`localStorage`. It does not yet use tenant authentication, cloud persistence,
or cross-device synchronization. The upstream private-workspace design is a
useful implementation reference, not evidence that the capability is live.

Future synchronization must follow these rules:

- Keep guest and account profiles separate.
- Verify identity server-side and derive ownership from the verified identity.
- Preserve offline local edits and do not silently overwrite stale revisions.
- Preserve both conflicting versions until the user explicitly resolves them.
- Keep transient windows, focus, boot, and animation state device-local.
- Treat local browser storage as unencrypted; never claim that an app lock is
  encryption at rest.

## Verification boundary

The static project catalog check proves that the directory and HTML entry point
exist. The added platform tests verify route registration and key security
properties. A browser-based end-to-end pass, accessibility review, mobile
layout review, and real multi-device sync test remain release work.
