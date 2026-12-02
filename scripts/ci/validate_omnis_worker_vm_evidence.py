#!/usr/bin/env python3
"""Validate that OMNIS machine and container evidence belongs to one CircleCI VM run."""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any


EXPECTED_JOB = "omnis-worker-vm-acceptance"
PROBE_KEYS = {
    "capabilities_dropped",
    "no_new_privileges",
    "root_filesystem_read_only",
    "external_network_unreachable",
}


def _required_text(document: Mapping[str, Any], key: str, label: str) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}.{key} must be a non-empty string")
    return value


def validate_evidence(machine: Any, evidence: Any, probe: Any) -> None:
    """Reject missing, mismatched, or incomplete evidence before artifact storage."""
    if not isinstance(machine, Mapping):
        raise ValueError("machine execution evidence must be a JSON object")
    if not isinstance(evidence, Mapping):
        raise ValueError("worker VM evidence must be a JSON object")
    if not isinstance(probe, Mapping):
        raise ValueError("container probe evidence must be a JSON object")

    machine_fields = (
        "circleci_build_url",
        "circleci_workflow_id",
        "circleci_job",
        "circleci_build_num",
        "circleci_sha",
        "hostname",
        "boot_id",
        "kernel",
    )
    for field in machine_fields:
        _required_text(machine, field, "machine")

    if machine.get("machine_executor") is not True:
        raise ValueError("machine execution evidence does not identify a machine executor")
    if machine["circleci_job"] != EXPECTED_JOB:
        raise ValueError("machine execution evidence belongs to an unexpected CircleCI job")

    circleci = evidence.get("circleci")
    outer_vm = evidence.get("outer_vm")
    container = evidence.get("container")
    if not isinstance(circleci, Mapping):
        raise ValueError("worker VM CircleCI identity must be a JSON object")
    if not isinstance(outer_vm, Mapping):
        raise ValueError("worker VM host identity must be a JSON object")
    if not isinstance(container, Mapping):
        raise ValueError("worker VM container evidence must be a JSON object")

    identity_pairs = (
        (machine, "circleci_build_url", circleci, "build_url"),
        (machine, "circleci_workflow_id", circleci, "workflow_id"),
        (machine, "circleci_job", circleci, "job"),
        (machine, "circleci_build_num", circleci, "build_num"),
        (machine, "circleci_sha", circleci, "git_sha"),
        (machine, "hostname", outer_vm, "hostname"),
        (machine, "boot_id", outer_vm, "boot_id"),
        (machine, "kernel", outer_vm, "kernel"),
    )
    for left, left_key, right, right_key in identity_pairs:
        expected = _required_text(left, left_key, "machine")
        actual = _required_text(right, right_key, "worker VM")
        if expected != actual:
            raise ValueError(f"machine and worker VM evidence disagree on {left_key}")

    if container.get("teardown") != "verified_removed":
        raise ValueError("container teardown is not independently verified")
    exit_code = evidence.get("exit_code")
    if type(exit_code) is not int or exit_code != 0:
        raise ValueError("worker VM evidence does not report a successful integer exit code")

    if set(probe) != PROBE_KEYS:
        raise ValueError("container probe evidence has an unexpected schema")
    if any(probe.get(key) is not True for key in PROBE_KEYS):
        raise ValueError("container probe evidence does not verify every isolation invariant")


def _read_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--artifact-dir",
        type=Path,
        default=Path("/tmp/omnis-worker-acceptance"),
    )
    args = parser.parse_args(argv)
    root = args.artifact_dir

    try:
        validate_evidence(
            _read_json(root / "machine-job-execution.json"),
            _read_json(root / "worker-vm-isolation-evidence.json"),
            _read_json(root / "container-probe.json"),
        )
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"OMNIS worker VM evidence rejected: {exc}", file=sys.stderr)
        return 1

    print("Verified CircleCI build, VM identity, runtime isolation, and teardown provenance.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
