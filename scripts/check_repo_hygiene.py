"""Repository hygiene ratchet.

Scans tracked files for:
  - oversized files (> MAX_BYTES)
  - committed databases / key stores / bytecode
  - committed dependency or cache directories
  - secret-shaped strings (tokens, private key headers)

Known, reviewed existing findings are listed in scripts/hygiene-allowlist.txt as
"<rule> <path>" lines. Any finding not on that list fails the check, so new
violations cannot land. Allowlist entries that no longer match are reported
as stale so they can be removed. Removing an allowlisted item is the owner's
decision; this script never deletes anything.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024
SCAN_TEXT_LIMIT = 2 * 1024 * 1024
ALLOWLIST = Path("scripts/hygiene-allowlist.txt")

FORBIDDEN_SUFFIXES = (
    ".db", ".sqlite", ".sqlite3", ".sqlite-wal", ".sqlite-shm",
    ".keystore", ".jks", ".p12", ".pfx", ".pyc",
)
FORBIDDEN_DIR_PARTS = {"node_modules", ".venv", "venv", "__pycache__", ".gradle"}
SECRET_PATTERNS = {
    "github-token": re.compile(rb"ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{20,}"),
    "circleci-token": re.compile(rb"CCIPAT_[A-Za-z0-9_]{20,}"),
    "aws-access-key": re.compile(rb"AKIA[0-9A-Z]{16}"),
    "slack-token": re.compile(rb"xox[baprs]-[A-Za-z0-9-]{10,}"),
    "private-key": re.compile(rb"-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
}


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], check=True, capture_output=True).stdout
    return [p for p in out.decode("utf-8", "surrogateescape").split("\0") if p]


def findings_for(path: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    file = Path(path)
    if not file.is_file():
        return found
    parts = set(file.parts)
    if parts & FORBIDDEN_DIR_PARTS:
        found.append(("forbidden-dir", path))
    if path.lower().endswith(FORBIDDEN_SUFFIXES):
        found.append(("forbidden-file", path))
    size = file.stat().st_size
    if size > MAX_BYTES:
        found.append(("oversized", path))
    if size <= SCAN_TEXT_LIMIT:
        data = file.read_bytes()
        if b"\0" not in data:
            for rule, pattern in SECRET_PATTERNS.items():
                if pattern.search(data):
                    found.append((f"secret:{rule}", path))
    return found


def load_allowlist() -> set[tuple[str, str]]:
    if not ALLOWLIST.is_file():
        return set()
    entries = set()
    for raw in ALLOWLIST.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        rule, _, path = line.partition(" ")
        entries.add((rule, path.strip()))
    return entries


def main() -> int:
    current: set[tuple[str, str]] = set()
    for path in tracked_files():
        current.update(findings_for(path))

    allowed = load_allowlist()
    new = sorted(current - allowed)
    stale = sorted(allowed - current)

    for rule, path in stale:
        print(f"STALE ALLOWLIST (remove the entry): {rule} {path}")
    if new:
        for rule, path in new:
            print(f"NEW VIOLATION: {rule} {path}", file=sys.stderr)
        print(f"{len(new)} new hygiene violation(s). Remove the item or get it reviewed and add it to {ALLOWLIST}.", file=sys.stderr)
        return 1
    print(f"Repository hygiene OK: {len(current)} known finding(s), all allowlisted.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
