# TITAN Ω — Computational Workspace

TITAN Ω is a standalone, local-first browser desktop environment with a multi-window shell and a collection of productivity, creative, and developer tools. The imported release contains the desktop shell, terminal, code editor, notes, tasks, whiteboard, Markdown editor, file manager, system monitor, music synthesizer, world clock, Pomodoro timer, local Cosmos AI demo, and other built-in apps.

## Run

Open `index.html` in a modern browser, or serve this directory with any static HTTP server. It has no required backend, build step, database, or package installation.

From the repository root, the OMNIS gateway can serve it at:

`/sites/titan-omega/`

## Data and security boundary

- Workspace state is stored locally in the browser's `localStorage`. It is not currently account-synchronized, encrypted at rest, or backed up to OMNIS.
- The application does not call a project API or open a WebSocket in this imported version. Google Fonts are loaded from Google's font CDN.
- Markdown previews restrict links to HTTP(S)/mailto and images to HTTPS or same-origin URLs, with escaped rendered attributes.\n- The Code Editor remains available for editing, but its Run action is deliberately disabled in this integrated copy. The upstream implementation used `new Function` in the page's own origin, which could expose same-origin workspace data to arbitrary code entered there. Re-enable execution only after a separately reviewed, isolated runner with resource limits exists.
- The terminal is a virtual filesystem and command simulator; it is not a host operating-system shell.
- The local Cosmos AI, weather, presence, and system-monitor demonstrations are local simulations, not connected production services or verified live measurements.
- Do not treat the local workspace lock as encryption. Use a private browser/OS profile on shared devices.

## Source provenance

Imported from [Leonydis138/Titan](https://github.com/Leonydis138/Titan), source path `artifacts/titan-omega/index.html`, upstream commit `20fe33b5872b70707525602a1a6a704fc031f1a0` (2026-11-05). The imported HTML is kept as a standalone static application; the Replit React scaffold in the upstream repository is not part of this runtime.

The upstream repository's root package manifest declares MIT. The imported HTML is attributed to its original project; consult the upstream repository for current licensing and source history.

## Planned OMNIS integration

The first integration is static hosting and project-catalog discovery. Account identity, private workspace synchronization, export/restore, and conflict resolution remain separate implementation work. The reviewed product design is in the upstream repository at `docs/superpowers/specs/2026-11-05-private-workspace-accounts-sync-design.md`; none of those account/sync capabilities are claimed as implemented here.
