# Project catalog validation contract

The root `projects.json` catalog is the authoritative inventory for repository automation. Every entry must include a `validation` object with exactly two fields:

```json
{
  "validation": {
    "test": "available",
    "build": "structural"
  }
}
```

## Capability states

| State | Meaning | CI interpretation |
|---|---|---|
| `available` | A concrete automated command or test suite exists. | Executed by CI when the project is in the relevant workflow matrix. |
| `none` | No automated check is currently declared. | Not selected as a passing test; remains visible as an explicit gap. |
| `structural` | Only a limited repository-shape or syntax check is available. | HTML entry points are checked; Python projects receive `compileall`. These are never reported as functional tests. |
| `deferred` | Execution requires a missing reproducible runner, environment, or safe prerequisite. | Not counted as passed; the reason belongs in this document or the roadmap. |

The two fields are independent. A project can have tests but no safe CI build, or a build command but no test suite.

## Current exceptions

- `apps/web/vantage-ars`: its build command also runs database migrations. The root CI must not run that side-effecting command without an isolated migration database, so build validation is deferred.
- `apps/mobile/synapse-os`: tests and debug APK assembly are available through the CircleCI Android executor, which supplies Gradle and the Android SDK without relying on a checked-in wrapper. Physical-device validation remains deferred.
- Other Android/Expo clients remain deferred until their own reproducible build/test inputs are present; the Synapse pipeline is not evidence for those separate apps.
- `apps/web/sa-threads`: cataloged as a Node project, but currently has an HTML entry point and no root `package.json`; only structural validation is declared.
- `research/circuit-lower-bounds`: its only test under `tests/` is a placeholder assertion. It is deliberately marked deferred rather than advertised as a meaningful test suite.

## Enforcement

The CI catalog jobs in GitHub Actions and CircleCI validate:
- every project has both capability fields and uses an allowed state;
- a Node test marked available has a supported test script;
- a Node build marked available has a build script;
- a Python test marked available has actual pytest-style test files;
- structural HTML checks have an entry point;
- the executable test/build matrices contain only projects marked `available`;
- CircleCI runs Python `compileall` for projects whose build capability is `structural`;
- the Android capability marked available is backed by the dedicated Synapse OS CircleCI test/build job.

A skipped, absent, structural, or deferred check must never be described as a functional test pass. Changing a capability state requires a real repository change and corresponding validation evidence.
