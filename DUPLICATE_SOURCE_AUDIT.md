# Imported source mirror comparison

Baseline: default branch `main`, tree `d9f0c96f50073e73d5a47d5e738eca87573ea655`. Comparison rule: remove the leading `merged/sources/` prefix and compare each remaining file path to the same path at repository root. Blob SHA equality is exact content identity.

- Imported files with a same-path root counterpart: **4843**
- Exact same-blob matches: **4765**
- Same-path but different-content files: **78**

## Divergent same-path pairs

These are not safe to delete or overwrite automatically. The canonical candidate is the root path; review the differences and select/merge the intended version before retiring the imported copy.

- `merged/sources/.github/workflows/ci.yml` → `.github/workflows/ci.yml` (import d243b15bdb6e0133d28deac091cf6d2a1ebb2d2f; root 40d1cbed1094a41d9eb9c3ee26205e6742a71d29)
- `merged/sources/.gitignore` → `.gitignore` (import 1e514f4d5d6757621c2002ed6ac0c59423b84887; root 187d48076873206665f3595b67aa9134187475b0)
- `merged/sources/README.md` → `README.md` (import 52b154b2f6ed8358a86fde3372b00fb08429919d; root 52016bfe767aea5c684db145528fe86614fb9d68)
- `merged/sources/apps/mobile/synapse-os/.env.example` → `apps/mobile/synapse-os/.env.example` (import 1234e8c91b3c8af5fc7c57b4a953c127fda514e5; root 98a3dd4ea101a17090ed828bb741e77141d01be1)
- `merged/sources/apps/mobile/synapse-os/.gitignore` → `apps/mobile/synapse-os/.gitignore` (import 2cbead96443141841569282794b6230b99022fba; root a7c23397987e052e01062bd9a8d390c7fd87b195)
- `merged/sources/apps/mobile/synapse-os/README.md` → `apps/mobile/synapse-os/README.md` (import 3f4a0d94d310d76c500cc1b7b28cc1202824f116; root 7a81159fc74e5967168d6b945d24aa57f812d017)
- `merged/sources/apps/mobile/synapse-os/app/build.gradle.kts` → `apps/mobile/synapse-os/app/build.gradle.kts` (import 5a378aa39a0e917b9be2367650105ff3241a52b7; root f2b82b9a11cbf165f75806864a576bc081013f6e)
- `merged/sources/apps/mobile/synapse-os/app/src/androidTest/java/com/example/ExampleInstrumentedTest.kt` → `apps/mobile/synapse-os/app/src/androidTest/java/com/example/ExampleInstrumentedTest.kt` (import 6436111cf681c41f689956a86ac082d74d6ed744; root 791229e654656bbbcfb2a3299a71ef729c48c78f)
- `merged/sources/apps/mobile/synapse-os/app/src/main/AndroidManifest.xml` → `apps/mobile/synapse-os/app/src/main/AndroidManifest.xml` (import 5927aac3fcdf48bf34d7cf5c069739b6281561ea; root 788533caa9f5645bc359338ece618f756892c072)
- `merged/sources/apps/mobile/synapse-os/app/src/main/java/com/example/MainActivity.kt` → `apps/mobile/synapse-os/app/src/main/java/com/example/MainActivity.kt` (import 38a49aebdc2418d5b6a87b2bcd65b86985bc37ab; root ce0406daca4d83cb37804c546356c96037577cbc)
- `merged/sources/apps/mobile/synapse-os/app/src/main/res/values/strings.xml` → `apps/mobile/synapse-os/app/src/main/res/values/strings.xml` (import 9ad81016d7c505cbf1c978432dd95a82e89c2488; root 4937d55106d469793ad8b45faebfe63251ca2f3f)
- `merged/sources/apps/mobile/synapse-os/app/src/test/java/com/example/ExampleRobolectricTest.kt` → `apps/mobile/synapse-os/app/src/test/java/com/example/ExampleRobolectricTest.kt` (import 1f0e609794206c4e186d7287ea99a648f2dc4798; root 1acc48c8e0567d6d6479fcc06232054fd0736d44)
- `merged/sources/apps/mobile/synapse-os/build.gradle.kts` → `apps/mobile/synapse-os/build.gradle.kts` (import 61e44dc88d13978a2bd2179d12a6599956a50ab0; root 25f01aa0f3995ae70b071e842e2b16dc594e25c7)
- `merged/sources/apps/mobile/synapse-os/gradle.properties` → `apps/mobile/synapse-os/gradle.properties` (import 53254149d5729f5084b4c9443002afa539167848; root 61b0fbb65be0c01844723a84d4699aa6ede4a400)
- `merged/sources/apps/mobile/synapse-os/metadata.json` → `apps/mobile/synapse-os/metadata.json` (import 10f21c9a9b82f2a661abc3000e7760e4a3497eec; root 56ffe84f891ea5d77f3d6f8951a2f6336c2aa39e)
- `merged/sources/apps/mobile/synapse-os/settings.gradle.kts` → `apps/mobile/synapse-os/settings.gradle.kts` (import 4a3e87f90b46d3d3a3c72a0bda8faa5bf9cbdc3b; root fd8c989001bc892b2b8901c7368a8553cdd8f2f9)
- `merged/sources/apps/web/codeevolve-ai/package-lock.json` → `apps/web/codeevolve-ai/package-lock.json` (import f739b465476f34edfc09db0d46f820294b4bb34a; root 6ab649da40a4868ac1bd19cfe4c267964c93ac27)
- `merged/sources/apps/web/codeevolve-ai/package.json` → `apps/web/codeevolve-ai/package.json` (import 91ec5a57e4ce27c08b24ffc01489030e32d37062; root ccfdbfe29a11633926e67980c2bf8a85ce73bbaf)
- `merged/sources/apps/web/codeevolve-ai/server/index.ts` → `apps/web/codeevolve-ai/server/index.ts` (import 8a9b9ff85be54d45ecad01af59e8076d577fe58d; root 6958a173c05a20ae2db5d97493c42fdcb960cf60)
- `merged/sources/apps/web/neural-sovereign/package-lock.json` → `apps/web/neural-sovereign/package-lock.json` (import 0bc8a58197f53c8ca3bdaa8d03d6c80309a59883; root 4cabcd18ec1758c06ba8041af9eaf90fdf64f87d)
- `merged/sources/apps/web/neural-sovereign/package.json` → `apps/web/neural-sovereign/package.json` (import 1169a589bb48f2e3550387d4a754f525f20a969d; root 1a7a36522539c89ad2ba70fb678a70ef3ca374ce)
- `merged/sources/apps/web/neural-sovereign/server.ts` → `apps/web/neural-sovereign/server.ts` (import 57e5e45cd036cf68124ca193dd549e0da8152e31; root 35965d30de9f9cc0f8eadb768adec061879b6b89)
- `merged/sources/apps/web/omnigpt-web/README.md` → `apps/web/omnigpt-web/README.md` (import 1d48bdc0b2af4563179f088a0268efdb05e2f25e; root b0cd95e171975721b7cacbe1e47403b2e1b65f13)
- `merged/sources/apps/web/omnigpt-web/package.json` → `apps/web/omnigpt-web/package.json` (import 6f47217a542a5fd0919ec6deaa5c939e71781591; root 115538f3714abd271207460a84dacb8251e3a6d3)
- `merged/sources/apps/web/omnigpt-web/src/App.jsx` → `apps/web/omnigpt-web/src/App.jsx` (import 94915a5e7f1a088623bbd3d24cfcdcf324e7ede5; root 1bba2d4e8c63ff4eb85cda9663d66f7715fd08e3)
- `merged/sources/apps/web/omnigpt-web/src/services/api.js` → `apps/web/omnigpt-web/src/services/api.js` (import 182246d458fe56988e9b982ced7232194be6ac35; root dce1359d7543c3ce3ae55f354d2315358c6883cd)
- `merged/sources/apps/web/project-genesis/package.json` → `apps/web/project-genesis/package.json` (import 9ed6e6db47b3ffe95664fcdf9d2c8e5e390f5d4e; root dab171a56c821378909ea07979a04957e0c990b7)
- `merged/sources/apps/web/quantum-flow-os/package-lock.json` → `apps/web/quantum-flow-os/package-lock.json` (import 7d9c9283e177f1e18ef3bc269e5cee71e5d9b9d4; root 9cc52922d35be01b6c80dfcb043b61442bdadea0)
- `merged/sources/apps/web/quantum-flow-os/package.json` → `apps/web/quantum-flow-os/package.json` (import 578016444550bea73b1754a162597e46428d57db; root d512bf09887d80f2a3c965e43271787105fa23da)
- `merged/sources/apps/web/quantum-flow-os/prototypes/vite-ui/package-lock.json` → `apps/web/quantum-flow-os/prototypes/vite-ui/package-lock.json` (import d2c4c16b354c316c6bd6e498c337645c4ef49090; root 955b720da51924ce2b5366329444e5f12933880b)
- `merged/sources/apps/web/site-mirror-studio/Create-Attachments/artifacts/api-server/ensure-browser.mjs` → `apps/web/site-mirror-studio/Create-Attachments/artifacts/api-server/ensure-browser.mjs` (import a48f3c6ab0caa3dac2a3e62766a74f1f17ad7e5b; root 550748cb19cc632992a75b98f12c3a482e4826ea)
- `merged/sources/apps/web/site-mirror-studio/Create-Attachments/artifacts/api-server/package.json` → `apps/web/site-mirror-studio/Create-Attachments/artifacts/api-server/package.json` (import cbf9d447c7d879c0d2d7c12c8c03ef70a8d57bc4; root 41451be6115e0b18f5a9508dd6060449ba8d9a84)
- `merged/sources/apps/web/site-mirror-studio/Create-Attachments/artifacts/api-server/src/lib/mirror-jobs.ts` → `apps/web/site-mirror-studio/Create-Attachments/artifacts/api-server/src/lib/mirror-jobs.ts` (import 107d7297fbbc97df968ad6607eea624e604f6c7f; root 85468877b21116b71d5d163c5ead0213f3d81510)
- `merged/sources/apps/web/site-mirror-studio/Create-Attachments/pnpm-lock.yaml` → `apps/web/site-mirror-studio/Create-Attachments/pnpm-lock.yaml` (import ff4303e28641e6ded4b045beff75db4082398a76; root ce6dc9c89b7ea8e5ba9803e1ad3aed6949c73ef6)
- `merged/sources/apps/web/site-mirror-studio/Create-Attachments/pnpm-workspace.yaml` → `apps/web/site-mirror-studio/Create-Attachments/pnpm-workspace.yaml` (import b421985ab20441fc325ca76e349cc679c1e81a6a; root f78b93cb258b71adb4bb5f2301dea957e12e1d55)
- `merged/sources/apps/web/site-mirror-studio/artifacts/api-server/package.json` → `apps/web/site-mirror-studio/artifacts/api-server/package.json` (import cbf9d447c7d879c0d2d7c12c8c03ef70a8d57bc4; root ec51d8effb44c0b3292d477ebb03c15ea7f4863a)
- `merged/sources/apps/web/site-mirror-studio/artifacts/mockup-sandbox/package.json` → `apps/web/site-mirror-studio/artifacts/mockup-sandbox/package.json` (import 06cb214013f0fc10820f971f8d23fe2ccae58369; root 16a83013dd42d08b3f6aec1a22965963886d8e1f)
- `merged/sources/apps/web/site-mirror-studio/artifacts/site-mirror/package.json` → `apps/web/site-mirror-studio/artifacts/site-mirror/package.json` (import 983e0cb86730e1e6429f840ab005c75b4ed2cdcd; root 174aa0818e7597011230975c23b3a64f79bb0085)
- `merged/sources/apps/web/site-mirror-studio/lib/api-spec/package.json` → `apps/web/site-mirror-studio/lib/api-spec/package.json` (import 83e8971975590849277914e59bc65db2ab6bd18f; root a0fe4c545c938b5ade5ccc729ae86dfde5fed9f2)
- `merged/sources/apps/web/site-mirror-studio/lib/db/package.json` → `apps/web/site-mirror-studio/lib/db/package.json` (import 81f34ff8fec0750106669976f0195ccfc57f8e01; root d106a16d2a5923f6e476fc9c2e57c3f92ad6b7fc)
- `merged/sources/apps/web/site-mirror-studio/pnpm-lock.yaml` → `apps/web/site-mirror-studio/pnpm-lock.yaml` (import ff4303e28641e6ded4b045beff75db4082398a76; root 881d82b29cac28c9206823397ae9e7dc3988703a)
- `merged/sources/apps/web/site-mirror-studio/pnpm-workspace.yaml` → `apps/web/site-mirror-studio/pnpm-workspace.yaml` (import 6023e8c583a9cfa56ed32be17e94be078f9fa256; root 67aea814ea9cc7db3645e53c05284e68b7da97f0)
- `merged/sources/apps/web/site-mirror-studio/site-mirror-main/artifacts/api-server/ensure-browser.mjs` → `apps/web/site-mirror-studio/site-mirror-main/artifacts/api-server/ensure-browser.mjs` (import e33143b0a460b687edaf00197a5d0dd19e9ef2c4; root e0970920fb1f4ca32916e55053c73ce30a07ef38)
- `merged/sources/apps/web/site-mirror-studio/site-mirror-main/artifacts/api-server/launch-browser.mjs` → `apps/web/site-mirror-studio/site-mirror-main/artifacts/api-server/launch-browser.mjs` (import 9dca44284dc7912c12c3f6b0070be8ea6dd7479f; root 67ce5cfe82a2d9ed4ac042bb27287a4ffe234001)
- `merged/sources/apps/web/site-mirror-studio/site-mirror-main/artifacts/api-server/package.json` → `apps/web/site-mirror-studio/site-mirror-main/artifacts/api-server/package.json` (import ef858f444805796cf58285cd4f35a5bfd584d52b; root 7818ff2949cac7c4e07067e84c35e9653727b6e2)
- `merged/sources/apps/web/site-mirror-studio/site-mirror-main/package.json` → `apps/web/site-mirror-studio/site-mirror-main/package.json` (import ec7a7bbe3a79dfe45341023f8b03d23a5f30f317; root 7878827573b620004a1f3343e6daa88791e45c60)
- `merged/sources/apps/web/site-mirror-studio/site-mirror-main/pnpm-lock.yaml` → `apps/web/site-mirror-studio/site-mirror-main/pnpm-lock.yaml` (import ecee48302023ce837eb41e5db1a9c6026f8d9d7a; root a2fb58826683dba3469247fcbbd2efdb290f1290)
- `merged/sources/apps/web/site-mirror-studio/site-mirror-main/pnpm-workspace.yaml` → `apps/web/site-mirror-studio/site-mirror-main/pnpm-workspace.yaml` (import b46e5fd39f1d2a143dfc18ec0288a9711af6f643; root 6d3924dfb2a32e34f3d463b2edf8a94369d3cfe2)
- `merged/sources/apps/web/site-mirror-studio/sitemirror-main/artifacts/api-server/ensure-browser.mjs` → `apps/web/site-mirror-studio/sitemirror-main/artifacts/api-server/ensure-browser.mjs` (import 99c5076628445805084056d5f7407b9c266425d0; root edd7a6a90fbc436f456b34e2053343ca73b63ef2)
- `merged/sources/apps/web/site-mirror-studio/sitemirror-main/artifacts/api-server/package.json` → `apps/web/site-mirror-studio/sitemirror-main/artifacts/api-server/package.json` (import ec7a7bbe3a79dfe45341023f8b03d23a5f30f317; root 7878827573b620004a1f3343e6daa88791e45c60)
- `merged/sources/apps/web/site-mirror-studio/sitemirror-main/pnpm-lock.yaml` → `apps/web/site-mirror-studio/sitemirror-main/pnpm-lock.yaml` (import 1865af837bf0e748a9a269e55fdd562db66b6fc4; root c45a4535a0a2c885f13678a7da0cae764dfb3d6b)
- `merged/sources/apps/web/site-mirror-studio/sitemirror-main/pnpm-workspace.yaml` → `apps/web/site-mirror-studio/sitemirror-main/pnpm-workspace.yaml` (import cb5f645620210f25daeec39bd8297208c41f9529; root 49c451ba80412c580cec57e257037611d80a0d25)
- `merged/sources/apps/web/vantage-ars/package-lock.json` → `apps/web/vantage-ars/package-lock.json` (import 041182c6f89644f5b8ec2c8eae05706408b70da1; root 07c459e1858d641da0c240d876a36bb6a0156eb5)
- `merged/sources/apps/web/vantage-ars/package.json` → `apps/web/vantage-ars/package.json` (import b9703f1b4738dd5e1691686d3524dd89b218cc55; root 30d4fa1aaad6460d0b0dc2926d4e2ca69992ef1f)
- `merged/sources/apps/web/vantage-ars/scripts/cloudflare-check.mjs` → `apps/web/vantage-ars/scripts/cloudflare-check.mjs` (import c30190b0f60aeaff22562ee3e8ecac81b81d65bd; root c619ad23d6093dff099c2aa99498e17f0fa58fde)
- `merged/sources/apps/web/vantage-ars/scripts/cloudflare-check.test.mjs` → `apps/web/vantage-ars/scripts/cloudflare-check.test.mjs` (import 70ce097df16930fa85d5ea94644cb4d8211acdaf; root 714e1fced17bcdf61f1b5b2f32d5b307a581d025)
- `merged/sources/apps/web/vantage-ars/scripts/migrate.mjs` → `apps/web/vantage-ars/scripts/migrate.mjs` (import ede826e20dd14e14c5eabf16f93ed633d9a5bda2; root 1093757b595cae7cee23f5c194e36d0fabd086a9)
- `merged/sources/apps/web/vantage-ars/src/lib/office/ai-provider.test.ts` → `apps/web/vantage-ars/src/lib/office/ai-provider.test.ts` (import bbbaab40c2d9e3d286b9c549269f772ca6a5d457; root 393e614ea313043db1d746770f12e882e48e0940)
- `merged/sources/apps/web/vantage-ars/src/lib/office/ai-provider.ts` → `apps/web/vantage-ars/src/lib/office/ai-provider.ts` (import 4b5732b06fdb46de7bd337b6e00de9772c6089eb; root bfb3112d81ed0bd8f84c544e14e734006405cd84)
- `merged/sources/apps/web/vantage-ars/src/lib/office/ai.server.ts` → `apps/web/vantage-ars/src/lib/office/ai.server.ts` (import 9d85b90062e7f7ab79305e29a2952ffa07578607; root c64f64f774e8d0347a97429eced3d242c4735c86)
- `merged/sources/apps/web/vantage-ars/src/lib/office/cost.test.ts` → `apps/web/vantage-ars/src/lib/office/cost.test.ts` (import 90604326413a7d23339744b201eaef98f0c997fc; root ee1a985de49f31da436484a05b9c9a04194ea899)
- `merged/sources/apps/web/vantage-ars/src/lib/office/cost.ts` → `apps/web/vantage-ars/src/lib/office/cost.ts` (import d18f9bc592a28c687695fb4946acd2ee9f4ed8d4; root 0d54b37a2002005ce29eb8530773ab5c22d0513f)
- `merged/sources/apps/web/vantage-ars/src/routes/api/ai/status.ts` → `apps/web/vantage-ars/src/routes/api/ai/status.ts` (import 236b039d9efbcf03ca984572ccd3813f8818c1ff; root e28310aaaaa4f8723866979899120bbc5ec6de12)
- `merged/sources/apps/web/vantage-ars/vercel.json` → `apps/web/vantage-ars/vercel.json` (import 9e942a2528e4c8c26a2660cd2b03d7a100aecbb6; root ca4cdf6b7428824fa129b6770c081d659fbd17b4)
- `merged/sources/apps/web/vantage-ars/workspace-v2/package-lock.json` → `apps/web/vantage-ars/workspace-v2/package-lock.json` (import 4078894269d6255872f967b4657b8a2921032233; root 3cb91c95ae7aee575b9ce8db1dbee628d6fbc3b8)
- `merged/sources/apps/web/vantage-ars/workspace-v2/package.json` → `apps/web/vantage-ars/workspace-v2/package.json` (import a137955dac91cb87dced1f3d5c6020927f49f1f3; root c8e4103e4497ec3a9e2654105e6786b478a43217)
- `merged/sources/docs/MIGRATION.md` → `docs/MIGRATION.md` (import d6b2f0f681449e4fc9929b9100deb76af6c80cf3; root 8d11a72d0de54388f7f1f2489d0ce5593cfef787)
- `merged/sources/projects.json` → `projects.json` (import 01ce007c5d57a558fc1ee756f89e62ddebeb1f39; root 233445cd48116996fafe50deb6c4da478cd92357)
- `merged/sources/research/circuit-lower-bounds/requirements.txt` → `research/circuit-lower-bounds/requirements.txt` (import 68aa58a67d3a260bc09584bfebf059691e71bd84; root 781fa1cc175c162c0b857ca27a3b98408ac76cd4)
- `merged/sources/research/circuit-lower-bounds/uv.lock` → `research/circuit-lower-bounds/uv.lock` (import 961d089ed0b2380edb56245906046be2399d02e2; root 5318fafa74a467cf1018603258d89921599143b9)
- `merged/sources/research/uuma/README.md` → `research/uuma/README.md` (import 88ef9b37a57bb1d8630f39bfa93bfb86ee984cb0; root bb26af62dd58d39599fea2b1187219ac7254c6c8)
- `merged/sources/research/uuma/pyproject.toml` → `research/uuma/pyproject.toml` (import 0ae92220abb739ea0c57ea3045ba1ceb6a53caae; root 4d168f4ced228e9a5ae793abe4b7a01b4e15d67d)
- `merged/sources/research/uuma/src/uuma/wallet/hd.py` → `research/uuma/src/uuma/wallet/hd.py` (import 98efdb8fb8551794849068959c397be166253f6e; root c805d0f4a90bb347ef55eedb44522278ded0433e)
- `merged/sources/scripts/projects.sh` → `scripts/projects.sh` (import 519f5a113cd585fcc0ffabb93567a026766ca85e; root f7294d99c92fb1d8916539350939139b9e19e0c0)
- `merged/sources/services/autonomous-ai/requirements.txt` → `services/autonomous-ai/requirements.txt` (import a648c76fa413641de473324abc18e12a551efa77; root b235b4fb8a395ea014de857fc5e5a2ea2946a50e)
- `merged/sources/services/covenant/backend/requirements-full.txt` → `services/covenant/backend/requirements-full.txt` (import 03984062151e7b4fda2aba29f74b83fd83baa7e7; root 5b94fa4a93d7cbbac3be7fa9c945683ba6232e55)
- `merged/sources/services/covenant/backend/requirements-variants.txt` → `services/covenant/backend/requirements-variants.txt` (import 47c0170406e06f71ee0276eef711557d8d3d1cec; root b08587a378e0827967e562c4163cbdf25da71143)
- `merged/sources/services/covenant/backend/requirements.txt` → `services/covenant/backend/requirements.txt` (import a662c9905946092ab0440b507d928b06824dbfc7; root 28b0e4e7f9aded39123371265c4628adce39e4dc)

## Interpretation and disposition

- Exact same-blob pairs are byte-identical at this baseline, but still require confirmation that the root copy is the maintained source before deleting archive history.
- Divergent pairs require a content-level diff and project-owner decision. The SHA values identify the exact compared blobs.
- Imported paths with no root counterpart may contain unique material and must remain until inventoried and explicitly dispositioned.
- This report is a snapshot; regenerate after changes to either tree.
