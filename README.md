# all-projects

Unified monorepo of all projects by **Juan-Louw Greyling** (juanlouw.greyling@gmail.com).
Full history of the previously imported original repos is preserved. TITAN Ω is imported as a maintained static snapshot; its upstream source history remains at [Leonydis138/Titan](https://github.com/Leonydis138/Titan).

**New: [`merged/`](./merged)** holds a verbatim copy of everything (`merged/sources`) plus **OMNIS** (`merged/platform`), one platform that combines the projects' features behind a single API and console.

**OMNIS Command** is the responsive engineering operator app at [`apps/web/omnis-command`](./apps/web/omnis-command), served through OMNIS at `/sites/omnis-command/`.

## ATLAS integration

[ATLAS — Global Intelligence & Systems Command Platform](https://github.com/brandedglamory/Atlas) is linked as a pinned Git submodule at [`integrations/atlas`](./integrations/atlas). OMNIS remains the system of record and control plane; ATLAS remains an independently deployable intelligence subsystem. See [`docs/ATLAS_INTEGRATION.md`](./docs/ATLAS_INTEGRATION.md) for the integration boundary, pinned upstream revision, deployment restrictions and staged adapter plan.

| Area | What lives here |
|---|---|
| `apps/web` | Web apps: OMNIS Command, Vantage-ARS, OmniGPT, Quantum Flow OS, Neural Sovereign, Project Genesis, CodeEvolveAI, TITAN Ω, Site Mirror Studio, SA Threads, SAT portal |
| `apps/sites` | Static sites: portfolio, Jacobs Bay |
| `apps/mobile` | Android (Kotlin) and React Native/Expo apps |
| `services` | Python services: COVENANT (3 repos merged into one tested package), AEON engine, autonomous agent, Codegenie, Streamlit apps |
| `integrations/atlas` | Pinned ATLAS upstream repository (Git submodule; separate runtime and database) |
| `research` | P vs NP / circuit lower bounds / UUMA proof-of-work research |
| `tools` | OMGithub automation, self-improving code analyzer |
| `archive` | Empty/stub repos kept for reference |

OMNIS exposes an authenticated, metadata-only ATLAS integration status endpoint at `GET /v1/integrations/atlas/status`. Configure `ATLAS_PUBLIC_URL` as a bare HTTPS origin to report a configured-but-unverified endpoint; this does not perform a health probe or share authentication with ATLAS. See [the integration boundary](./docs/ATLAS_INTEGRATION.md).\n\n## Use
```bash
make list                        # all projects + type
make install P=services/covenant # install one project
make test                        # test everything (slow)
git submodule update --init --recursive integrations/atlas
```
`projects.json` is the machine-readable catalog; `docs/MIGRATION.md` maps old repo names to new paths. TITAN Ω is available through the OMNIS gateway at `/sites/titan-omega/`.

See [ROADMAP.md](./ROADMAP.md) for the staged engineering plan and current CI limitations.
