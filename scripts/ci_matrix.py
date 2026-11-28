"""Print tab-separated catalog rows for CI loops: path, kind, dir.

usage: ci_matrix.py test|build
  test  -> projects with validation.test == available (excluding merged/platform, run by its own job)
  build -> projects with validation.build == available and kind node/expo/pnpm
"""
import json
import sys
from pathlib import Path

mode = sys.argv[1] if len(sys.argv) > 1 else ""
if mode not in {"test", "build"}:
    raise SystemExit("usage: ci_matrix.py test|build")

for p in json.loads(Path("projects.json").read_text(encoding="utf-8"))["projects"]:
    if mode == "test" and p["validation"]["test"] == "available" and p["path"] != "merged/platform":
        print(p["path"], p["kind"], p.get("dir", p["path"]), sep="\t")
    if mode == "build" and p["validation"]["build"] == "available" and p["kind"] in {"node", "expo", "pnpm"}:
        print(p["path"], p["kind"], p.get("dir", p["path"]), sep="\t")
