"""Validate projects.json and every declared capability. Used by .circleci/config.yml and .github/workflows/ci.yml."""
import json
import subprocess
from pathlib import Path

catalog = json.loads(Path("projects.json").read_text(encoding="utf-8"))
projects = catalog.get("projects")
if not isinstance(projects, list) or not projects:
    raise SystemExit("projects.json must contain a non-empty projects array")
seen = set()
supported = {"node", "expo", "pnpm", "python", "static", "android"}
states = {"available", "none", "structural", "deferred"}
for item in projects:
    if not isinstance(item, dict):
        raise SystemExit("project entries must be objects")
    path = item.get("path")
    kind = item.get("kind")
    directory = item.get("dir", path)
    candidate = Path(directory)
    if not isinstance(path, str) or not path or path in seen:
        raise SystemExit(f"invalid or duplicate project path: {path!r}")
    seen.add(path)
    if kind not in supported:
        raise SystemExit(f"unsupported project kind: {kind!r}")
    if candidate.is_absolute() or ".." in candidate.parts or not candidate.is_dir():
        raise SystemExit(f"missing or unsafe project directory: {directory}")
    validation = item.get("validation")
    if not isinstance(validation, dict) or set(validation) != {"test", "build"}:
        raise SystemExit(f"{path}: validation.test and validation.build are required")
    if any(state not in states for state in validation.values()):
        raise SystemExit(f"{path}: invalid validation capability state")
    if kind in {"node", "expo", "pnpm"}:
        manifest = candidate / "package.json"
        scripts = json.loads(manifest.read_text(encoding="utf-8")).get("scripts", {}) if manifest.is_file() else {}
        if validation["test"] == "available" and not ("test" in scripts or "test:security" in scripts):
            raise SystemExit(f"{path}: test marked available but no supported package script exists")
        if validation["build"] == "available" and "build" not in scripts:
            raise SystemExit(f"{path}: build marked available but no package build script exists")
        if validation["test"] == "structural" and not any(candidate.rglob("index.html")):
            raise SystemExit(f"{path}: structural HTML validation requires index.html")
    if kind == "python" and validation["test"] == "available":
        test_files = list(candidate.rglob("test_*.py")) + list(candidate.rglob("*_test.py"))
        if not test_files:
            raise SystemExit(f"{path}: test marked available but no pytest files exist")
    if kind == "static":
        if validation["test"] != "structural" or validation["build"] != "structural":
            raise SystemExit(f"{path}: static projects require structural test/build states")
        if not any(candidate.rglob("index.html")):
            raise SystemExit(f"{path}: static project has no index.html")
    if kind == "android":
        gradle_files = list(candidate.glob("build.gradle")) + list(candidate.glob("build.gradle.kts")) + list(candidate.glob("app/build.gradle")) + list(candidate.glob("app/build.gradle.kts"))
        if not gradle_files:
            raise SystemExit(f"{path}: Android Gradle build files are missing")
        if validation["test"] == "available" and not (candidate / "app/src/test").is_dir():
            raise SystemExit(f"{path}: Android tests marked available but app/src/test is missing")
    if kind == "python" and validation["build"] == "structural":
        subprocess.run(["python", "-m", "compileall", "-q", str(candidate)], check=True)
    print(f"CATALOG OK: {path} [test={validation['test']}, build={validation['build']}]")
print(f"Validated {len(projects)} catalog entries and all declared capabilities.")
