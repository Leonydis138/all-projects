"""Regression tests for the opt-in DigitalOcean worker acceptance evidence packet."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


SCRIPT = Path(__file__).parents[3] / "scripts/ci/validate_omnis_digitalocean_worker_evidence.py"
SPEC = importlib.util.spec_from_file_location("omnis_digitalocean_evidence", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


def _write_json(path: Path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


@pytest.fixture
def packet(tmp_path):
    circleci = {
        "build_url": "https://app.circleci.com/pipelines/circleci/12345678-1234-1234-1234-123456789abc/98765432-1234-1234-1234-123456789abc/workflows/aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee/jobs/7426",
        "workflow_id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
        "job": "omnis-digitalocean-worker-acceptance",
        "build_num": "7426",
        "git_sha": "a" * 40,
        "project": "Leonydis138/all-projects",
    }
    lifecycle = {
        "schema": "omnis.digitalocean-worker-lifecycle.v1",
        "provider": "digitalocean",
        "region": "fra1",
        "size": "s-2vcpu-4gb",
        "image": "ubuntu-24-04-x64",
        "circleci": circleci,
        "droplet": {
            "id": "123456789",
            "ipv4": "192.0.2.10",
            "host_key_fingerprint": "SHA256:" + "A" * 43,
            "deletion": "verified_absent",
        },
        "firewall": {"id": "fw-123", "deletion": "verified_absent"},
        "temporary_ssh_key": {"id": "987654", "deletion": "verified_absent"},
        "exit_code_after_cleanup": 0,
    }
    remote = {
        "schema": "omnis.worker-vm-isolation-evidence.v1",
        "outer_vm": {"hostname": "remote-host", "boot_id": "boot-id", "kernel": "6.8.0"},
        "container": {
            "name": "omnis-acceptance-local-123",
            "id": "b" * 64,
            "image_digest_ref": "python@sha256:" + "c" * 64,
            "teardown": "verified_removed",
        },
        "exit_code": 0,
    }
    inspect = [{
        "Id": "b" * 64,
        "Name": "/omnis-acceptance-local-123",
        "Config": {"Image": "python@sha256:" + "c" * 64},
        "HostConfig": {
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "CapAdd": None,
            "SecurityOpt": ["no-new-privileges:true"],
            "Privileged": False,
            "PidsLimit": 128,
            "Memory": 1073741824,
            "MemorySwap": 1073741824,
            "NanoCpus": 1000000000,
            "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=16m"},
        },
    }]
    probe = {
        "capabilities_dropped": True,
        "no_new_privileges": True,
        "root_filesystem_read_only": True,
        "external_network_unreachable": True,
    }

    _write_json(tmp_path / "digitalocean-lifecycle-evidence.json", lifecycle)
    _write_json(tmp_path / "digitalocean-host-isolation-evidence.json", remote)
    _write_json(tmp_path / "container-inspect.json", inspect)
    _write_json(tmp_path / "container-probe.json", probe)
    artifact_names = (
        "digitalocean-host-isolation-evidence.json",
        "container-inspect.json",
        "container-probe.json",
    )
    host = {
        "schema": "omnis.digitalocean-host-evidence.v1",
        "provider": "digitalocean",
        "droplet_id": "123456789",
        "ipv4": "192.0.2.10",
        "firewall_id": "fw-123",
        "ssh_host_key_fingerprint": "SHA256:" + "A" * 43,
        "circleci": circleci,
        "remote_artifacts_sha256": {
            name: hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()
            for name in artifact_names
        },
    }
    _write_json(tmp_path / "digitalocean-host-evidence.json", host)
    return tmp_path


def _rewrite_host_hash(packet, filename):
    host_path = packet / "digitalocean-host-evidence.json"
    host = json.loads(host_path.read_text(encoding="utf-8"))
    host["remote_artifacts_sha256"][filename] = hashlib.sha256(
        (packet / filename).read_bytes()
    ).hexdigest()
    _write_json(host_path, host)


def test_accepts_complete_digitalocean_evidence_packet(packet):
    MODULE.validate_packet(packet)


def test_rejects_evidence_from_another_circleci_project(packet):
    path = packet / "digitalocean-lifecycle-evidence.json"
    lifecycle = json.loads(path.read_text(encoding="utf-8"))
    lifecycle["circleci"]["project"] = "Leonydis137/Omni"
    _write_json(path, lifecycle)
    with pytest.raises(ValueError, match="unexpected CircleCI project"):
        MODULE.validate_packet(packet)


def test_rejects_host_and_lifecycle_circleci_identity_mismatch(packet):
    path = packet / "digitalocean-host-evidence.json"
    host = json.loads(path.read_text(encoding="utf-8"))
    host["circleci"]["build_num"] = "7427"
    _write_json(path, host)
    with pytest.raises(ValueError, match="disagree on CircleCI identity"):
        MODULE.validate_packet(packet)


@pytest.mark.parametrize(
    ("section", "field", "value", "message"),
    [
        ("droplet", "deletion", "not_verified", "droplet deletion"),
        ("firewall", "deletion", "not_verified", "firewall deletion"),
        ("temporary_ssh_key", "deletion", "not_verified", "SSH key deletion"),
    ],
)
def test_rejects_unverified_provider_resource_cleanup(packet, section, field, value, message):
    path = packet / "digitalocean-lifecycle-evidence.json"
    lifecycle = json.loads(path.read_text(encoding="utf-8"))
    lifecycle[section][field] = value
    _write_json(path, lifecycle)
    with pytest.raises(ValueError, match=message):
        MODULE.validate_packet(packet)


def test_rejects_host_evidence_bound_to_another_droplet(packet):
    path = packet / "digitalocean-host-evidence.json"
    host = json.loads(path.read_text(encoding="utf-8"))
    host["droplet_id"] = "999999999"
    _write_json(path, host)
    with pytest.raises(ValueError, match="droplet identity"):
        MODULE.validate_packet(packet)


def test_rejects_remote_artifact_digest_mismatch(packet):
    path = packet / "container-probe.json"
    probe = json.loads(path.read_text(encoding="utf-8"))
    probe["external_network_unreachable"] = False
    _write_json(path, probe)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        MODULE.validate_packet(packet)


def test_rejects_false_isolation_probe_even_when_manifest_is_updated(packet):
    path = packet / "container-probe.json"
    probe = json.loads(path.read_text(encoding="utf-8"))
    probe["external_network_unreachable"] = False
    _write_json(path, probe)
    _rewrite_host_hash(packet, "container-probe.json")
    with pytest.raises(ValueError, match="every isolation invariant"):
        MODULE.validate_packet(packet)


def test_rejects_weakened_docker_inspect_even_when_manifest_is_updated(packet):
    path = packet / "container-inspect.json"
    inspect = json.loads(path.read_text(encoding="utf-8"))
    inspect[0]["HostConfig"]["NetworkMode"] = "bridge"
    _write_json(path, inspect)
    _rewrite_host_hash(packet, "container-inspect.json")
    with pytest.raises(ValueError, match="required isolation settings"):
        MODULE.validate_packet(packet)


def test_cli_fails_closed_when_an_artifact_is_missing(packet, capsys):
    (packet / "container-probe.json").unlink()
    assert MODULE.main(["--artifact-dir", str(packet)]) == 1
    assert "OMNIS DigitalOcean evidence rejected" in capsys.readouterr().err
