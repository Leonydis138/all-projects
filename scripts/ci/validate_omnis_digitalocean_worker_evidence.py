#!/usr/bin/env python3
"""Fail-closed validation for the opt-in DigitalOcean worker acceptance packet."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import ipaddress
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID


EXPECTED_PROJECT = "Leonydis138/all-projects"
EXPECTED_JOB = "omnis-digitalocean-worker-acceptance"
REMOTE_ARTIFACTS = {
    "digitalocean-host-isolation-evidence.json",
    "container-inspect.json",
    "container-probe.json",
}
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


def _canonical_uuid(value: str, label: str) -> None:
    try:
        parsed = UUID(value)
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError(f"{label} must be a canonical UUID") from exc
    if str(parsed) != value:
        raise ValueError(f"{label} must be a canonical UUID")


def _validate_circleci(circleci: Any, label: str) -> None:
    if not isinstance(circleci, Mapping):
        raise ValueError(f"{label} CircleCI identity must be a JSON object")
    for field in ("build_url", "workflow_id", "job", "build_num", "git_sha", "project"):
        _required_text(circleci, field, label)
    if circleci["project"] != EXPECTED_PROJECT:
        raise ValueError(f"{label} belongs to an unexpected CircleCI project")
    if circleci["job"] != EXPECTED_JOB:
        raise ValueError(f"{label} belongs to an unexpected CircleCI job")
    if re.fullmatch(r"[1-9][0-9]*", circleci["build_num"]) is None:
        raise ValueError(f"{label}.build_num must be a positive decimal string")
    if re.fullmatch(r"[0-9a-fA-F]{40}", circleci["git_sha"]) is None:
        raise ValueError(f"{label}.git_sha must be a 40-character hexadecimal SHA")
    _canonical_uuid(circleci["workflow_id"], f"{label}.workflow_id")
    parsed = urlsplit(circleci["build_url"])
    if (
        parsed.scheme != "https"
        or parsed.hostname != "app.circleci.com"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(f"{label}.build_url must be a canonical HTTPS CircleCI URL")


def _load(root: Path, filename: str) -> Any:
    with (root / filename).open(encoding="utf-8") as handle:
        return json.load(handle)


def _validate_container_evidence(remote: Any, probe: Any, inspect: Any) -> None:
    if not isinstance(remote, Mapping):
        raise ValueError("remote host isolation evidence must be a JSON object")
    if remote.get("schema") != "omnis.worker-vm-isolation-evidence.v1":
        raise ValueError("remote host isolation evidence has an unexpected schema")
    container = remote.get("container")
    if not isinstance(container, Mapping):
        raise ValueError("remote container evidence must be a JSON object")
    if container.get("teardown") != "verified_removed":
        raise ValueError("remote container teardown is not independently verified")
    if type(remote.get("exit_code")) is not int or remote["exit_code"] != 0:
        raise ValueError("remote isolation probe did not report a successful integer exit code")
    image = _required_text(container, "image_digest_ref", "remote container")
    if re.fullmatch(r"python@sha256:[0-9a-f]{64}", image) is None:
        raise ValueError("remote container image must be digest-pinned")
    container_id = _required_text(container, "id", "remote container")
    if re.fullmatch(r"[0-9a-f]{64}", container_id) is None:
        raise ValueError("remote container ID must be 64 lowercase hexadecimal characters")

    if not isinstance(probe, Mapping) or set(probe) != PROBE_KEYS:
        raise ValueError("remote container probe has an unexpected evidence schema")
    if any(probe.get(key) is not True for key in PROBE_KEYS):
        raise ValueError("remote container probe does not verify every isolation invariant")

    spec = importlib.util.spec_from_file_location(
        "omnis_worker_vm_evidence_validator",
        Path(__file__).with_name("validate_omnis_worker_vm_evidence.py"),
    )
    if spec is None or spec.loader is None:
        raise ValueError("could not load the shared Docker inspect validator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.validate_container_inspect(remote, inspect)


def validate_packet(root: Path) -> None:
    lifecycle = _load(root, "digitalocean-lifecycle-evidence.json")
    host = _load(root, "digitalocean-host-evidence.json")
    remote = _load(root, "digitalocean-host-isolation-evidence.json")
    inspect = _load(root, "container-inspect.json")
    probe = _load(root, "container-probe.json")

    if not isinstance(lifecycle, Mapping):
        raise ValueError("DigitalOcean lifecycle evidence must be a JSON object")
    if lifecycle.get("schema") != "omnis.digitalocean-worker-lifecycle.v1":
        raise ValueError("DigitalOcean lifecycle evidence has an unexpected schema")
    if lifecycle.get("provider") != "digitalocean":
        raise ValueError("lifecycle provider must be digitalocean")
    if lifecycle.get("region") != "fra1" or lifecycle.get("size") != "s-2vcpu-4gb":
        raise ValueError("lifecycle region or droplet size does not match the acceptance profile")
    if lifecycle.get("image") != "ubuntu-24-04-x64":
        raise ValueError("lifecycle image does not match the Ubuntu 24.04 acceptance profile")
    _validate_circleci(lifecycle.get("circleci"), "lifecycle")

    droplet = lifecycle.get("droplet")
    firewall = lifecycle.get("firewall")
    ssh_key = lifecycle.get("temporary_ssh_key")
    if not isinstance(droplet, Mapping) or not isinstance(firewall, Mapping) or not isinstance(ssh_key, Mapping):
        raise ValueError("lifecycle resource records must be JSON objects")
    droplet_id = _required_text(droplet, "id", "droplet")
    if re.fullmatch(r"[1-9][0-9]*", droplet_id) is None:
        raise ValueError("droplet.id must be a positive DigitalOcean resource ID")
    ipv4 = _required_text(droplet, "ipv4", "droplet")
    try:
        ipaddress.IPv4Address(ipv4)
    except ipaddress.AddressValueError as exc:
        raise ValueError("droplet.ipv4 must be a valid IPv4 address") from exc
    fingerprint = _required_text(droplet, "host_key_fingerprint", "droplet")
    if re.fullmatch(r"SHA256:[A-Za-z0-9+/]{20,60}", fingerprint) is None:
        raise ValueError("droplet host key fingerprint has an unexpected format")
    if droplet.get("deletion") != "verified_absent":
        raise ValueError("DigitalOcean droplet deletion is not independently verified")

    firewall_id = _required_text(firewall, "id", "firewall")
    if firewall.get("deletion") != "verified_absent":
        raise ValueError("DigitalOcean firewall deletion is not independently verified")
    ssh_key_id = _required_text(ssh_key, "id", "temporary_ssh_key")
    if re.fullmatch(r"[1-9][0-9]*", ssh_key_id) is None:
        raise ValueError("temporary SSH key ID must be a positive decimal string")
    if ssh_key.get("deletion") != "verified_absent":
        raise ValueError("temporary SSH key deletion is not independently verified")
    if type(lifecycle.get("exit_code_after_cleanup")) is not int or lifecycle["exit_code_after_cleanup"] != 0:
        raise ValueError("lifecycle cleanup did not report a successful integer exit code")

    if not isinstance(host, Mapping) or host.get("schema") != "omnis.digitalocean-host-evidence.v1":
        raise ValueError("DigitalOcean host evidence has an unexpected schema")
    if host.get("provider") != "digitalocean":
        raise ValueError("host evidence provider must be digitalocean")
    if host.get("droplet_id") != droplet_id or host.get("ipv4") != ipv4:
        raise ValueError("host evidence does not match the lifecycle droplet identity")
    if host.get("firewall_id") != firewall_id:
        raise ValueError("host evidence does not match the lifecycle firewall identity")
    if host.get("ssh_host_key_fingerprint") != fingerprint:
        raise ValueError("host evidence does not match the lifecycle SSH host key")
    _validate_circleci(host.get("circleci"), "host evidence")
    if dict(host["circleci"]) != dict(lifecycle["circleci"]):
        raise ValueError("host and lifecycle evidence disagree on CircleCI identity")

    hashes = host.get("remote_artifacts_sha256")
    if not isinstance(hashes, Mapping) or set(hashes) != REMOTE_ARTIFACTS:
        raise ValueError("host evidence has an incomplete remote artifact digest manifest")
    for filename in sorted(REMOTE_ARTIFACTS):
        expected = hashes.get(filename)
        if not isinstance(expected, str) or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
            raise ValueError(f"host evidence has an invalid SHA-256 for {filename}")
        actual = hashlib.sha256((root / filename).read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(f"remote artifact SHA-256 mismatch for {filename}")

    _validate_container_evidence(remote, probe, inspect)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-dir", type=Path, default=Path("/tmp/omnis-digitalocean-acceptance"))
    args = parser.parse_args(argv)
    try:
        validate_packet(args.artifact_dir)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"OMNIS DigitalOcean evidence rejected: {exc}", file=sys.stderr)
        return 1
    print("Verified DigitalOcean project provenance, host/resource identity, remote isolation evidence, artifact digests, and provider-side cleanup.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
