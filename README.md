# all-projects

Unified monorepo of all projects by **Juan-Louw Greyling** (juanlouw.greyling@gmail.com).
Full history of the previously imported original repos is preserved. TITAN Ω is imported as a maintained static snapshot; its upstream source history remains at [Leonydis138/Titan](https://github.com/Leonydis138/Titan).

**New: [`merged/`](./merged)** holds a verbatim copy of everything (`merged/sources`) plus **OMNIS** (`merged/platform`), one platform that combines the projects' features behind a single API and console.

**OMNIS Command** is the responsive engineering operator app at [`apps/web/omnis-command`](./apps/web/omnis-command), served through OMNIS at `/sites/omnis-command/`.

| Area | What lives here |
|---|---|
| `apps/web` | Web apps: OMNIS Command, Vantage-ARS, OmniGPT, Quantum Flow OS, Neural Sovereign, Project Genesis, CodeEvolveAI, TITAN Ω, Site Mirror Studio, SA Threads, SAT portal |
| `apps/sites` | Static sites: portfolio, Jacobs Bay |
| `apps/mobile` | Android (Kotlin) and React Native/Expo apps |
| `services` | Python services: COVENANT (3 repos merged into one tested package), AEON engine, autonomous agent, Codegenie, Streamlit apps |
| `research` | P vs NP / circuit lower bounds / UUMA proof-of-work research |
| `tools` | OMGithub automation, self-improving code analyzer |
| `archive` | Empty/stub repos kept for reference |

## Use
```bash
make list                        # all projects + type
make install P=services/covenant # install one project
make test                        # test everything (slow)
```
`projects.json` is the machine-readable catalog; `docs/MIGRATION.md` maps old repo names to new paths. TITAN Ω is available through the OMNIS gateway at `/sites/titan-omega/`.

See [ROADMAP.md](./ROADMAP.md) for the staged engineering plan and current CI limitations.
