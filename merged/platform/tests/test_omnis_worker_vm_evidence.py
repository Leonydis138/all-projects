"""Regression tests for CircleCI machine and container evidence provenance."""
from __future__ import annotations

import importlib.util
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
        "circleci_build_url": "https://circleci.example/build/7426",
        "circleci_workflow_id": "workflow-123",
        "circleci_job": "omnis-worker-vm-acceptance",
        "circleci_build_num": "7426",
        "circleci_sha": "a" * 40,
        "hostname": "machine-123",
        "boot_id": "boot-123",
        "kernel": "6.8.0-test",
        "machine_executor": True,
    }
    evidence = {
        "circleci": {
            "build_url": machine["circleci_build_url"],
            "workflow_id": machine["circleci_workflow_id"],
            "job": machine["circleci_job"],
            "build_num": machine["circleci_build_num"],
            "git_sha": machine["circleci_sha"],
        },
        "outer_vm": {
            "hostname": machine["hostname"],
            "boot_id": machine["boot_id"],
            "kernel": machine["kernel"],
        },
        "container": {"teardown": "verified_removed"},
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


@pytest.mark.parametrize(
    ("section", "machine_key", "evidence_key"),
    [
        ("circleci", "circleci_build_url", "build_url"),
        ("circleci", "circleci_workflow_id", "workflow_id"),
        ("circleci", "circleci_job", "job"),
        ("circleci", "circleci_build_num", "build_num"),
        ("circleci", "circleci_sha", "git_sha"),
        ("outer_vm", "hostname", "hostname"),
        ("outer_vm", "boot_id", "boot_id"),
        ("outer_vm", "kernel", "kernel"),
    ],
)
def test_rejects_evidence_from_another_build_or_machine(
    valid_documents, section, machine_key, evidence_key
):
    machine, evidence, probe = valid_documents
    evidence[section][evidence_key] = "different-run"
    with pytest.raises(ValueError, match="disagree"):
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
