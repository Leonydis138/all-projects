#!/usr/bin/env python3
"""Read-only hygiene checks for tracked repository files."""
from __future__ import annotations
import os, re, subprocess, sys
from pathlib import PurePosixPath

MAX_BYTES = int(os.environ.get("REPO_MAX_FILE_BYTES", str(5 * 1024 * 1024)))
DB_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
GENERATED = {"node_modules", ".next", "dist", "build", "coverage", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "venv"}
PATTERNS = [
 ("private-key", re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
 ("github-token", re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
 ("github-pat", re.compile(rb"\bgithub_pat_[A-Za-z0-9_]{40,}\b")),
 ("openai-key", re.compile(rb"\bsk-(?:proj-)?[A-Za-z0-9_-]{30,}\b")),
 ("aws-key", re.compile(rb"\bAKIA[0-9A-Z]{16}\b")),
 ("secret-assignment", re.compile(rb"(?im)\b(?:api[_-]?key|access[_-]?token|client[_-]?secret|password)\s*[:=]\s*['\"][^'\"]{12,}['\"]")),
]
def main():
 files=subprocess.run(["git","ls-files","-z"],check=True,stdout=subprocess.PIPE).stdout.split(b"\0")
 failures=[]
 for raw in filter(None,files):
  name=raw.decode("utf-8","surrogateescape"); p=PurePosixPath(name)
  if set(p.parts)&GENERATED: failures.append(f"generated-artifact-path: {name}")
  if p.suffix.lower() in DB_SUFFIXES: failures.append(f"committed-database: {name}")
  try: size=os.path.getsize(name)
  except OSError: continue
  if size>MAX_BYTES: failures.append(f"oversized-file ({size} > {MAX_BYTES} bytes): {name}")
  if size>2*1024*1024: continue
  try:
   with open(name,"rb") as f: data=f.read()
  except OSError: continue
  for label,pattern in PATTERNS:
   if pattern.search(data):
    failures.append(f"possible-secret ({label}): {name}"); break
 if failures:
  print("Repository hygiene checks failed:")
  for item in failures: print(" - "+item)
  print("\nReview findings; do not delete data without owner approval.")
  return 1
 print(f"Repository hygiene checks passed ({len(files)-1} tracked files).")
 return 0
if __name__=="__main__": raise SystemExit(main())
