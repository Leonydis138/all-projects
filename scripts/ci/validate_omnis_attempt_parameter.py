#!/usr/bin/env python3
"""Validate the opt-in CircleCI attempt UUID without treating it as a secret."""
from __future__ import annotations

import os
import re
import sys
from uuid import UUID


CANONICAL_UUID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)


def validate(*, enabled: str, attempt_id: str) -> str | None:
    if enabled not in {"true", "false"}:
        raise ValueError("run_omnis_worker_vm_acceptance must be true or false")
    if enabled == "false":
        if attempt_id:
            raise ValueError("attempt UUID must be empty when VM acceptance is disabled")
        return None
    if not CANONICAL_UUID.fullmatch(attempt_id):
        raise ValueError("opt-in VM acceptance requires a canonical lowercase UUID attempt ID")
    if str(UUID(attempt_id)) != attempt_id:
        raise ValueError("attempt ID is not canonical")
    return attempt_id


def main() -> int:
    enabled = os.environ.get("RUN_OMNIS_WORKER_VM_ACCEPTANCE", "false")
    attempt_id = os.environ.get("OMNIS_VALIDATION_ATTEMPT_ID", "")
    try:
        validated = validate(enabled=enabled, attempt_id=attempt_id)
    except ValueError as exc:
        print(f"OMNIS acceptance parameter rejected: {exc}", file=sys.stderr)
        return 2
    if validated:
        print("Validated opt-in OMNIS attempt UUID.")
    else:
        print("OMNIS machine acceptance remains disabled.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
