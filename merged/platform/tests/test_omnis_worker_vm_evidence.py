"""Regression tests for CircleCI machine and container evidence provenance."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest


SCRIPT = Path(__file__).parents[3] / "scripts/ci/validate_omnis_worker_vm_evidence.py"
SPEC = importlib.util.spec_from_file_location("omnis_worker_vm_evidence", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


@pytest.fixture
def valid_documents():
    machine = {
        "circleci_build_url": (
            "https://app.circleci.com/jobs/circleci/"
            "c78be641-532b-4c1a-ae5a-ab20185a86a3/"
            "5a0c0a09-9671-47ea-94b3-13bd7939d4e7/7426"
        ),
        "circleci_workflow_id": "eb5c9349-b446-4f86-a2bc-df7e61d4617a",
        "circleci_job": "omnis-worker-vm-acceptance",
        "circleci_project": "Leonydis138/all-projects",
        "circleci_build_num": "7426",
        "circleci_sha": "a" * 40,
        "hostname": "machine-123",
        "boot_id": "6ba7b810-9dad-11d1-80b4-00c04fd430c8",
        "kernel": "6.8.0-test",
        "machine_executor": True,
    }
    evidence = {
        "circleci": {
            "build_url": machine["circleci_build_url"],
            "workflow_id": machine["circleci_workflow_id"],
            "job": machine["circleci_job"],
            "project": machine["circleci_project"],
            "build_num": machine["circleci_build_num"],
            "git_sha": machine["circleci_sha"],
        },
        "outer_vm": {
            "hostname": machine["hostname"],
            "boot_id": machine["boot_id"],
            "kernel": machine["kernel"],
        },
        "container": {
            "name": "omnis-acceptance-7426-123",
            "id": "a" * 64,
            "image_digest_ref": "python@sha256:" + "b" * 64,
            "teardown": "verified_removed",
        },
        "exit_code": 0,
    }
    probe = {
        "capabilities_dropped": True,
        "no_new_privileges": True,
        "root_filesystem_read_only": True,
        "external_network_unreachable": True,
    }
    return machine, evidence, probe


def test_accepts_matching_machine_vm_and_container_evidence(valid_documents):
    MODULE.validate_evidence(*valid_documents)


def test_rejects_machine_evidence_from_another_circleci_project(valid_documents):
    machine, evidence, probe = valid_documents
    machine["circleci_project"] = "Leonydis137/Omni"
    evidence["circleci"]["project"] = "Leonydis137/Omni"
    with pytest.raises(ValueError, match="unexpected CircleCI project"):
        MODULE.validate_evidence(machine, evidence, probe)


def test_rejects_circleci_project_mismatch_between_evidence_records(valid_documents):
    machine, evidence, probe = valid_documents
    evidence["circleci"]["project"] = "Leonydis137/Omni"
    with pytest.raises(ValueError, match="disagree on circleci_project"):
        MODULE.validate_evidence(machine, evidence, probe)


@pytest.mark.parametrize(
    ("section", "evidence_key"),
    [
        ("circleci", "build_url"),
        ("circleci", "workflow_id"),
        ("circleci", "job"),
        ("circleci", "build_num"),
        ("circleci", "git_sha"),
        ("outer_vm", "hostname"),
        ("outer_vm", "boot_id"),
        ("outer_vm", "kernel"),
    ],
)
def test_rejects_evidence_from_another_build_or_machine(
    valid_documents, section, evidence_key
):
    machine, evidence, probe = valid_documents
    evidence[section][evidence_key] = "different-run"
    with pytest.raises(ValueError, match="disagree"):
        MODULE.validate_evidence(machine, evidence, probe)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("circleci_workflow_id", "workflow-123", "canonical UUID"),
        ("circleci_workflow_id", "EB5C9349-B446-4F86-A2BC-DF7E61D4617A", "canonical UUID"),
        ("circleci_build_num", "0", "positive decimal"),
        ("circleci_build_num", "07426", "positive decimal"),
        ("circleci_build_num", "7426x", "positive decimal"),
        ("circleci_sha", "g" * 40, "40-character hexadecimal"),
        ("circleci_sha", "a" * 39, "40-character hexadecimal"),
        (
            "circleci_build_url",
            "http://app.circleci.com/jobs/circleci/"
            "c78be641-532b-4c1a-ae5a-ab20185a86a3/"
            "5a0c0a09-9671-47ea-94b3-13bd7939d4e7/7426",
            "canonical HTTPS",
        ),
        (
            "circleci_build_url",
            "https://example.com/jobs/circleci/"
            "c78be641-532b-4c1a-ae5a-ab20185a86a3/"
            "5a0c0a09-9671-47ea-94b3-13bd7939d4e7/7426",
            "canonical HTTPS",
        ),
        (
            "circleci_build_url",
            "https://app.circleci.com/jobs/circleci/"
            "c78be641-532b-4c1a-ae5a-ab20185a86a3/"
            "5a0c0a09-9671-47ea-94b3-13bd7939d4e7/7427",
            "build number does not match",
        ),
        (
            "circleci_build_url",
            "https://app.circleci.com/jobs/circleci/"
            "c78be641-532b-4c1a-ae5a-ab20185a86a3/"
            "5a0c0a09-9671-47ea-94b3-13bd7939d4e7/7426?other=run",
            "canonical HTTPS",
        ),
    ],
)
def test_rejects_malformed_circleci_run_identity(valid_documents, field, value, message):
    machine, evidence, probe = valid_documents
    machine[field] = value
    with pytest.raises(ValueError, match=message):
        MODULE.validate_evidence(machine, evidence, probe)


def test_rejects_noncanonical_boot_id(valid_documents):
    machine, evidence, probe = valid_documents
    machine["boot_id"] = "boot-123"
    evidence["outer_vm"]["boot_id"] = "boot-123"
    with pytest.raises(ValueError, match="machine.boot_id must be a canonical UUID"):
        MODULE.validate_evidence(machine, evidence, probe)

def test_rejects_non_machine_executor_evidence(valid_documents):
    machine, evidence, probe = valid_documents
    machine["machine_executor"] = 1
    with pytest.raises(ValueError, match="machine executor"):
        MODULE.validate_evidence(machine, evidence, probe)


def test_rejects_unexpected_circleci_job(valid_documents):
    machine, evidence, probe = valid_documents
    machine["circleci_job"] = "another-job"
    evidence["circleci"]["job"] = "another-job"
    with pytest.raises(ValueError, match="unexpected CircleCI job"):
        MODULE.validate_evidence(machine, evidence, probe)


def test_rejects_missing_machine_identity(valid_documents):
    machine, evidence, probe = valid_documents
    machine["circleci_build_num"] = ""
    with pytest.raises(ValueError, match="non-empty string"):
        MODULE.validate_evidence(machine, evidence, probe)


@pytest.mark.parametrize("teardown", ["failed", "verification_unavailable", "container_not_created", None])
def test_rejects_unverified_teardown(valid_documents, teardown):
    machine, evidence, probe = valid_documents
    evidence["container"]["teardown"] = teardown
    with pytest.raises(ValueError, match="teardown"):
        MODULE.validate_evidence(machine, evidence, probe)


@pytest.mark.parametrize("field", ["name", "id", "image_digest_ref"])
def test_rejects_missing_container_identity(valid_documents, field):
    machine, evidence, probe = valid_documents
    del evidence["container"][field]
    with pytest.raises(ValueError, match=rf"container\.{field}"):
        MODULE.validate_evidence(machine, evidence, probe)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("name", "omnis-acceptance-7427-123", "build number"),
        ("id", "container-id-123", "64-character lowercase Docker ID"),
        ("id", "A" * 64, "64-character lowercase Docker ID"),
        ("image_digest_ref", "python:3.12-slim", "digest-pinned Python image"),
        ("image_digest_ref", "python@sha256:" + "B" * 64, "digest-pinned Python image"),
    ],
)
def test_rejects_malformed_or_unbound_container_identity(valid_documents, field, value, message):
    machine, evidence, probe = valid_documents
    evidence["container"][field] = value
    with pytest.raises(ValueError, match=message):
        MODULE.validate_evidence(machine, evidence, probe)


@pytest.mark.parametrize("exit_code", [1, -1, True, "0", None])
def test_rejects_nonzero_or_non_integer_exit_code(valid_documents, exit_code):
    machine, evidence, probe = valid_documents
    evidence["exit_code"] = exit_code
    with pytest.raises(ValueError, match="integer exit code"):
        MODULE.validate_evidence(machine, evidence, probe)


def test_rejects_incomplete_or_false_probe_invariants(valid_documents):
    machine, evidence, probe = valid_documents
    probe["external_network_unreachable"] = False
    with pytest.raises(ValueError, match="every isolation invariant"):
        MODULE.validate_evidence(machine, evidence, probe)


def test_rejects_unexpected_probe_schema(valid_documents):
    machine, evidence, probe = valid_documents
    probe["unreviewed_field"] = True
    with pytest.raises(ValueError, match="unexpected schema"):
        MODULE.validate_evidence(machine, evidence, probe)


def test_cli_accepts_a_complete_artifact_packet(
    tmp_path, valid_documents, valid_container_inspect
):
    filenames = (
        "machine-job-execution.json",
        "worker-vm-isolation-evidence.json",
        "container-probe.json",
        "container-inspect.json",
    )
    documents = (*valid_documents, valid_container_inspect)
    for filename, document in zip(filenames, documents):
        (tmp_path / filename).write_text(json.dumps(document), encoding="utf-8")

    assert MODULE.main(["--artifact-dir", str(tmp_path)]) == 0


def test_cli_fails_closed_when_an_artifact_is_missing(tmp_path, valid_documents, capsys):
    machine, evidence, _probe = valid_documents
    (tmp_path / "machine-job-execution.json").write_text(
        json.dumps(machine), encoding="utf-8"
    )
    (tmp_path / "worker-vm-isolation-evidence.json").write_text(
        json.dumps(evidence), encoding="utf-8"
    )

    assert MODULE.main(["--artifact-dir", str(tmp_path)]) == 1
    assert "OMNIS worker VM evidence rejected" in capsys.readouterr().err



@pytest.fixture
def valid_container_inspect(valid_documents):
    _machine, evidence, _probe = valid_documents
    container = evidence["container"]
    return [
        {
            "Id": container["id"],
            "Name": "/" + container["name"],
            "Config": {"Image": container["image_digest_ref"]},
            "Mounts": [
                {"Type": "tmpfs", "Source": "", "Destination": "/tmp", "RW": True}
            ],
            "HostConfig": {
                "Binds": None,
                "Mounts": None,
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
        }
    ]


def test_accepts_docker_inspect_bound_to_the_evidence(valid_documents, valid_container_inspect):
    _machine, evidence, _probe = valid_documents
    MODULE.validate_container_inspect(evidence, valid_container_inspect)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("Id", "f" * 64, "ID does not match"),
        ("Name", "/omnis-acceptance-9999-123", "name does not match"),
    ],
)
def test_rejects_docker_inspect_from_another_container(
    valid_documents, valid_container_inspect, field, value, message
):
    _machine, evidence, _probe = valid_documents
    valid_container_inspect[0][field] = value
    with pytest.raises(ValueError, match=message):
        MODULE.validate_container_inspect(evidence, valid_container_inspect)


def test_rejects_docker_inspect_with_a_different_image(valid_documents, valid_container_inspect):
    _machine, evidence, _probe = valid_documents
    valid_container_inspect[0]["Config"]["Image"] = "python:3.12-slim"
    with pytest.raises(ValueError, match="image does not match"):
        MODULE.validate_container_inspect(evidence, valid_container_inspect)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("NetworkMode", "bridge"),
        ("ReadonlyRootfs", False),
        ("CapDrop", []),
        ("CapDrop", "ALL"),
        ("CapAdd", ["NET_ADMIN"]),
        ("CapAdd", False),
        ("SecurityOpt", []),
        ("SecurityOpt", "no-new-privileges:true"),
        ("Privileged", True),
        ("PidsLimit", 129),
        ("Memory", 0),
        ("MemorySwap", 0),
        ("NanoCpus", 0),
        ("Tmpfs", {"/tmp": "rw,exec,suid,size=1g"}),
    ],
)
def test_rejects_docker_inspect_without_required_isolation(
    valid_documents, valid_container_inspect, field, value
):
    _machine, evidence, _probe = valid_documents
    valid_container_inspect[0]["HostConfig"][field] = value
    with pytest.raises(ValueError, match="required isolation settings"):
        MODULE.validate_container_inspect(evidence, valid_container_inspect)


@pytest.mark.parametrize("inspect_document", [None, {}, [], [{}, {}]])
def test_rejects_missing_or_ambiguous_docker_inspect(
    valid_documents, inspect_document
):
    _machine, evidence, _probe = valid_documents
    with pytest.raises(ValueError, match="exactly one JSON object"):
        MODULE.validate_container_inspect(evidence, inspect_document)


def test_cli_fails_closed_when_container_inspect_is_missing(
    tmp_path, valid_documents
):
    filenames = (
        "machine-job-execution.json",
        "worker-vm-isolation-evidence.json",
        "container-probe.json",
    )
    for filename, document in zip(filenames, valid_documents):
        (tmp_path / filename).write_text(json.dumps(document), encoding="utf-8")

    assert MODULE.main(["--artifact-dir", str(tmp_path)]) == 1



@pytest.mark.parametrize(
    ("section", "field", "value", "message"),
    [
        ("inspect", "Mounts", [{"Type": "bind", "Source": "/host", "Destination": "/workspace", "RW": False}], "no_unapproved_container_mounts"),
        ("inspect", "Mounts", None, "no_unapproved_container_mounts"),
        ("host", "Binds", ["/host:/workspace:ro"], "no_host_bind_mounts"),
        ("host", "Mounts", [{"Type": "bind", "Source": "/host", "Target": "/workspace"}], "no_host_mount_definitions"),
        ("host", "Tmpfs", {"/tmp": "rw,noexec,nosuid,size=16m", "/run/secrets": "rw,size=1m"}, "tmpfs_is_bounded"),
    ],
)
def test_rejects_unapproved_container_mounts(
    valid_documents, valid_container_inspect, section, field, value, message
):
    _machine, evidence, _probe = valid_documents
    document = valid_container_inspect[0]
    target = document if section == "inspect" else document["HostConfig"]
    target[field] = value

    with pytest.raises(ValueError, match=message):
        MODULE.validate_container_inspect(evidence, valid_container_inspect)


@pytest.mark.parametrize(
    "mounts",
    [
        [],
        [{"Type": "tmpfs", "Source": "", "Destination": "/tmp", "RW": True}],
    ],
)
def test_accepts_only_the_expected_tmpfs_mount(valid_documents, valid_container_inspect, mounts):
    _machine, evidence, _probe = valid_documents
    valid_container_inspect[0]["Mounts"] = mounts
    MODULE.validate_container_inspect(evidence, valid_container_inspect)
