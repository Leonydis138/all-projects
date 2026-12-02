#!/usr/bin/env python3
"""Validate CircleCI worker evidence and its exact Docker isolation contract.

The acceptance container may expose only its bounded /tmp tmpfs. Host binds,
Docker-managed volumes, extra mounts, and extra tmpfs paths are rejected.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID


EXPECTED_JOB = "omnis-worker-vm-acceptance"
EXPECTED_PROJECT = "Leonydis138/all-projects"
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


def _is_canonical_uuid(value: str) -> bool:
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError):
        return False
    return str(parsed) == value


def _validate_circleci_identity(machine: Mapping[str, Any]) -> None:
    """Validate the syntax and internal consistency of CircleCI run identifiers."""
    build_num = machine["circleci_build_num"]
    if re.fullmatch(r"[1-9][0-9]*", build_num) is None:
        raise ValueError("machine.circleci_build_num must be a positive decimal string")

    workflow_id = machine["circleci_workflow_id"]
    if not _is_canonical_uuid(workflow_id):
        raise ValueError("machine.circleci_workflow_id must be a canonical UUID")

    commit_sha = machine["circleci_sha"]
    if re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha) is None:
        raise ValueError("machine.circleci_sha must be a 40-character hexadecimal commit SHA")

    build_url = machine["circleci_build_url"]
    parsed = urlsplit(build_url)
    if (
        parsed.scheme != "https"
        or parsed.netloc != "app.circleci.com"
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("machine.circleci_build_url must be a canonical HTTPS CircleCI job URL")

    path_parts = parsed.path.strip("/").split("/")
    if len(path_parts) != 5 or path_parts[:2] != ["jobs", "circleci"]:
        raise ValueError("machine.circleci_build_url must identify a CircleCI job")
    if path_parts[-1] != build_num:
        raise ValueError("machine.circleci_build_url build number does not match circleci_build_num")
    if any(not _is_canonical_uuid(part) for part in path_parts[2:4]):
        raise ValueError("machine.circleci_build_url must contain canonical organization and project UUIDs")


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
        "circleci_project",
        "circleci_build_num",
        "circleci_sha",
        "hostname",
        "boot_id",
        "kernel",
    )
    for field in machine_fields:
        _required_text(machine, field, "machine")

    _validate_circleci_identity(machine)
    if not _is_canonical_uuid(machine["boot_id"]):
        raise ValueError("machine.boot_id must be a canonical UUID")

    if machine.get("machine_executor") is not True:
        raise ValueError("machine execution evidence does not identify a machine executor")
    if machine["circleci_job"] != EXPECTED_JOB:
        raise ValueError("machine execution evidence belongs to an unexpected CircleCI job")
    if machine["circleci_project"] != EXPECTED_PROJECT:
        raise ValueError("machine execution evidence belongs to an unexpected CircleCI project")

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
        (machine, "circleci_project", circleci, "project"),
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

    container_name = _required_text(container, "name", "container")
    expected_name = rf"omnis-acceptance-{re.escape(machine['circleci_build_num'])}-[1-9][0-9]*"
    if re.fullmatch(expected_name, container_name) is None:
        raise ValueError("container.name must be bound to the CircleCI build number")

    container_id = _required_text(container, "id", "container")
    if re.fullmatch(r"[0-9a-f]{64}", container_id) is None:
        raise ValueError("container.id must be a 64-character lowercase Docker ID")

    image_digest_ref = _required_text(container, "image_digest_ref", "container")
    if re.fullmatch(r"python@sha256:[0-9a-f]{64}", image_digest_ref) is None:
        raise ValueError("container.image_digest_ref must be a digest-pinned Python image")

    if container.get("teardown") != "verified_removed":
        raise ValueError("container teardown is not independently verified")
    exit_code = evidence.get("exit_code")
    if type(exit_code) is not int or exit_code != 0:
        raise ValueError("worker VM evidence does not report a successful integer exit code")

    if set(probe) != PROBE_KEYS:
        raise ValueError("container probe evidence has an unexpected schema")
    if any(probe.get(key) is not True for key in PROBE_KEYS):
        raise ValueError("container probe evidence does not verify every isolation invariant")



def validate_container_inspect(evidence: Any, inspect_document: Any) -> None:
    """Verify the preserved Docker inspect record against the accepted evidence."""
    if not isinstance(evidence, Mapping):
        raise ValueError("worker VM evidence must be a JSON object")
    container = evidence.get("container")
    if not isinstance(container, Mapping):
        raise ValueError("worker VM container evidence must be a JSON object")
    if (
        not isinstance(inspect_document, list)
        or len(inspect_document) != 1
        or not isinstance(inspect_document[0], Mapping)
    ):
        raise ValueError("container inspect artifact must contain exactly one JSON object")

    expected_id = _required_text(container, "id", "container")
    expected_name = _required_text(container, "name", "container")
    expected_image = _required_text(container, "image_digest_ref", "container")
    inspected = inspect_document[0]

    if inspected.get("Id") != expected_id:
        raise ValueError("container inspect ID does not match worker VM evidence")
    if inspected.get("Name") != f"/{expected_name}":
        raise ValueError("container inspect name does not match worker VM evidence")

    config = inspected.get("Config")
    if not isinstance(config, Mapping) or config.get("Image") != expected_image:
        raise ValueError("container inspect image does not match the digest-pinned evidence")

    host = inspected.get("HostConfig")
    if not isinstance(host, Mapping):
        raise ValueError("container inspect HostConfig must be a JSON object")

    tmpfs = host.get("Tmpfs")
    tmpfs_options = (
        set(tmpfs.get("/tmp", "").split(","))
        if isinstance(tmpfs, Mapping) and isinstance(tmpfs.get("/tmp"), str)
        else set()
    )
    mounts = inspected.get("Mounts")
    only_bounded_tmpfs = (
        isinstance(mounts, list)
        and (
            not mounts
            or (
                len(mounts) == 1
                and isinstance(mounts[0], Mapping)
                and mounts[0].get("Type") == "tmpfs"
                and mounts[0].get("Destination") == "/tmp"
                and mounts[0].get("RW") is True
            )
        )
    )
    binds = host.get("Binds")
    host_mounts = host.get("Mounts")
    cap_drop = host.get("CapDrop")
    cap_add = host.get("CapAdd")
    security_opt = host.get("SecurityOpt")
    checks = {
        "no_host_bind_mounts": binds is None or binds == [],
        "no_host_mount_definitions": host_mounts is None or host_mounts == [],
        "no_unapproved_container_mounts": only_bounded_tmpfs,
        "network_none": host.get("NetworkMode") == "none",
        "readonly_rootfs": host.get("ReadonlyRootfs") is True,
        "all_capabilities_dropped": (
            isinstance(cap_drop, list)
            and all(isinstance(item, str) for item in cap_drop)
            and "ALL" in cap_drop
        ),
        "no_capabilities_added": (
            cap_add is None or (isinstance(cap_add, list) and not cap_add)
        ),
        "no_new_privileges": (
            isinstance(security_opt, list)
            and all(isinstance(item, str) for item in security_opt)
            and "no-new-privileges:true" in security_opt
        ),
        "not_privileged": host.get("Privileged") is False,
        "pids_limit_128": host.get("PidsLimit") == 128,
        "memory_limit_1g": host.get("Memory") == 1073741824,
        "memory_swap_limit_1g": host.get("MemorySwap") == 1073741824,
        "cpu_limit_1_core": host.get("NanoCpus") == 1000000000,
        "tmpfs_is_bounded": (
            isinstance(tmpfs, Mapping)
            and set(tmpfs) == {"/tmp"}
            and tmpfs_options == {"rw", "noexec", "nosuid", "size=16m"}
        ),
    }
    failed = [name for name, passed in checks.items() if not passed]
    if failed:
        raise ValueError(
            "container inspect does not verify the required isolation settings: "
            + ", ".join(failed)
        )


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
        evidence = _read_json(root / "worker-vm-isolation-evidence.json")
        validate_evidence(
            _read_json(root / "machine-job-execution.json"),
            evidence,
            _read_json(root / "container-probe.json"),
        )
        validate_container_inspect(
            evidence,
            _read_json(root / "container-inspect.json"),
        )
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"OMNIS worker VM evidence rejected: {exc}", file=sys.stderr)
        return 1

    print("Verified CircleCI build, VM identity, runtime isolation, and teardown provenance.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
