# Canonical locations: root paths vs `merged/sources`

Decision: **root paths are canonical.** Every catalog entry in `projects.json` points at a root directory. `merged/sources/` is a historical import snapshot and is not maintained, not built, and not tested by CI.

## Inventory (tracked files, as of this commit)

| Set | Count | Meaning |
|---|---|---|
| `merged/sources` files byte-identical to the root copy | 4790 | Redundant copies. Removal is an owner-approved cleanup. |
| `merged/sources` files that differ from root | 53 | Root has newer or fixed content. Do not restore from `merged/sources`. |
| `merged/sources` files with no root counterpart | 9 | Need owner review before any move or removal. |

Regenerate the lists with the byte-comparison snippet below. Do not hand-edit the counts.

## Differing files (root is newer; `merged/sources` must not be copied back)

- `.github/workflows/ci.yml`
- `.gitignore`
- `README.md`
- `apps/mobile/synapse-os/.env.example`
- `apps/mobile/synapse-os/.gitignore`
- `apps/mobile/synapse-os/README.md`
- `apps/mobile/synapse-os/app/build.gradle.kts`
- `apps/mobile/synapse-os/app/src/androidTest/java/com/example/ExampleInstrumentedTest.kt`
- `apps/mobile/synapse-os/app/src/main/AndroidManifest.xml`
- `apps/mobile/synapse-os/app/src/main/java/com/example/MainActivity.kt`
- `apps/mobile/synapse-os/app/src/main/res/values/strings.xml`
- `apps/mobile/synapse-os/app/src/test/java/com/example/ExampleRobolectricTest.kt`
- `apps/mobile/synapse-os/build.gradle.kts`
- `apps/mobile/synapse-os/gradle.properties`
- `apps/mobile/synapse-os/metadata.json`
- `apps/mobile/synapse-os/settings.gradle.kts`
- `apps/web/codeevolve-ai/package-lock.json`
- `apps/web/codeevolve-ai/package.json`
- `apps/web/codeevolve-ai/server/index.ts`
- `apps/web/neural-sovereign/package-lock.json`
- `apps/web/neural-sovereign/package.json`
- `apps/web/neural-sovereign/server.ts`
- `apps/web/project-genesis/package.json`
- `apps/web/quantum-flow-os/package-lock.json`
- `apps/web/quantum-flow-os/package.json`
- `apps/web/site-mirror-studio/artifacts/api-server/package.json`
- `apps/web/site-mirror-studio/artifacts/mockup-sandbox/package.json`
- `apps/web/site-mirror-studio/artifacts/site-mirror/package.json`
- `apps/web/site-mirror-studio/lib/api-spec/package.json`
- `apps/web/site-mirror-studio/lib/db/package.json`
- `apps/web/site-mirror-studio/pnpm-lock.yaml`
- `apps/web/site-mirror-studio/pnpm-workspace.yaml`
- `apps/web/site-mirror-studio/site-mirror-main/artifacts/api-server/package.json`
- `apps/web/site-mirror-studio/site-mirror-main/package.json`
- `apps/web/site-mirror-studio/site-mirror-main/pnpm-lock.yaml`
- `apps/web/site-mirror-studio/site-mirror-main/pnpm-workspace.yaml`
- `apps/web/site-mirror-studio/sitemirror-main/artifacts/api-server/package.json`
- `apps/web/site-mirror-studio/sitemirror-main/pnpm-lock.yaml`
- `apps/web/site-mirror-studio/sitemirror-main/pnpm-workspace.yaml`
- `apps/web/vantage-ars/package-lock.json`
- `apps/web/vantage-ars/package.json`
- `apps/web/vantage-ars/workspace-v2/package-lock.json`
- `apps/web/vantage-ars/workspace-v2/package.json`
- `docs/MIGRATION.md`
- `projects.json`
- `research/circuit-lower-bounds/requirements.txt`
- `research/uuma/pyproject.toml`
- `scripts/projects.sh`
- `services/autonomous-ai/autonomous_ai.py`
- `services/autonomous-ai/requirements.txt`
- `services/covenant/backend/requirements-full.txt`
- `services/covenant/backend/requirements-variants.txt`
- `services/covenant/backend/requirements.txt`

## Files only in `merged/sources` (owner review required)

- `REPOSITORY-IMPORT-REGISTER.json`
- `apps/mobile/synapse-os/app/src/test/java/com/example/GreetingScreenshotTest.kt`
- `apps/sites/jacobsbay-site/hts-cache/doit.log`
- `apps/sites/jacobsbay-site/hts-cache/new.lst`
- `apps/sites/jacobsbay-site/hts-cache/new.txt`
- `apps/sites/jacobsbay-site/hts-cache/new.zip`
- `apps/sites/jacobsbay-site/hts-cache/readme.txt`
- `apps/sites/jacobsbay-site/hts-cache/winprofile.ini`
- `apps/web/project-genesis/agent_experience.db`

## Known divergence to watch

- `merged/sources/apps/mobile/synapse-os/app/src/test/java/com/example/GreetingScreenshotTest.kt` still exists there. It was removed from the root project because it referenced a non-existent `Greeting` composable. Nothing in CI reads `merged/sources`, so this does not affect the build.

## Regenerate

```bash
git ls-files -z | python3 -c "
import sys,hashlib,subprocess
files=[f for f in sys.stdin.read().split('\0') if f]
h=lambda f: hashlib.sha256(open(f,'rb').read()).hexdigest()
src={f[len('merged/sources/'):]:f for f in files if f.startswith('merged/sources/')}
root={f for f in files if not f.startswith('merged/sources/')}
same=sum(1 for r,f in src.items() if r in root and h(f)==h(r))
diff=sum(1 for r,f in src.items() if r in root and h(f)!=h(r))
only=sum(1 for r in src if r not in root)
print('identical',same,'differs',diff,'source-only',only)"
```
