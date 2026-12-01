#!/usr/bin/env python3
"""Read-only hygiene checks for tracked repository files."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import PurePosixPath

MAX_BYTES = int(os.environ.get("REPO_MAX_FILE_BYTES", str(5 * 1024 * 1024)))
DB_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
GENERATED = {
    "node_modules", ".next", "dist", "build", "coverage", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "venv",
}
# WordPress ships maintained JavaScript modules under this source directory.
SOURCE_DIST_ALLOWLIST = ("wp-includes", "js", "dist")
PATTERNS = [
    ("private-key", re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("github-token", re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("github-pat", re.compile(rb"\bgithub_pat_[A-Za-z0-9_]{40,}\b")),
    ("openai-key", re.compile(rb"\bsk-(?:proj-)?[A-Za-z0-9_-]{30,}\b")),
    ("aws-key", re.compile(rb"\bAKIA[0-9A-Z]{16}\b")),
    ("secret-assignment", re.compile(
        rb"(?im)\b(?:api[_-]?key|access[_-]?token|client[_-]?secret|password)"
        rb"\s*[:=]\s*['\"][^'\"]{12,}['\"]"
    )),
]


def tracked_files() -> list[str]:
    output = subprocess.run(
        ["git", "ls-files", "-z"], check=True, stdout=subprocess.PIPE
    ).stdout
    return [item.decode("utf-8", "surrogateescape") for item in output.split(b"\0") if item]


def main() -> int:
    files = tracked_files()
    failures: list[str] = []
    for name in files:
        path = PurePosixPath(name)
        parts = path.parts
        source_dist = any(
            tuple(parts[index:index + 3]) == SOURCE_DIST_ALLOWLIST
            for index in range(max(0, len(parts) - 2))
        )
        if set(parts) & GENERATED and not source_dist:
            failures.append(f"generated-artifact-path: {name}")
        if path.suffix.lower() in DB_SUFFIXES:
            failures.append(f"committed-database: {name}")

        try:
            size = os.path.getsize(name)
        except OSError:
            continue
        if size > MAX_BYTES:
            failures.append(f"oversized-file ({size} > {MAX_BYTES} bytes): {name}")
        if size > 2 * 1024 * 1024:
            continue
        try:
            with open(name, "rb") as handle:
                data = handle.read()
        except OSError:
            continue
        for label, pattern in PATTERNS:
            if pattern.search(data):
                failures.append(f"possible-secret ({label}): {name}")
                break

    if failures:
        print("Repository hygiene checks failed:")
        for failure in failures:
            print(f" - {failure}")
        print("\nReview findings; do not delete data without owner approval.")
        return 1
    print(f"Repository hygiene checks passed ({len(files)} tracked files).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
