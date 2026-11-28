"""Structural checks for static, node-structural, python-structural and android projects."""
import json
import subprocess
from pathlib import Path

catalog = json.loads(Path("projects.json").read_text(encoding="utf-8"))
for item in catalog["projects"]:
    kind = item["kind"]
    directory = Path(item.get("dir", item["path"]))
    if kind == "static" or (kind in {"node", "expo", "pnpm"} and item["validation"]["test"] == "structural"):
        if not any(directory.rglob("index.html")):
            raise SystemExit(f"Structural project has no index.html: {item['path']}")
        print(f"STRUCTURAL OK: {item['path']}")
    if kind == "python" and item["validation"]["build"] == "structural":
        subprocess.run(["python", "-m", "compileall", "-q", str(directory)], check=True)
        print(f"PYTHON STRUCTURAL OK: {item['path']}")
    if kind == "android":
        if not any(directory.rglob("build.gradle*")):
            raise SystemExit(f"Android project has no Gradle build file: {item['path']}")
        print(f"ANDROID INPUTS OK: {item['path']}")
