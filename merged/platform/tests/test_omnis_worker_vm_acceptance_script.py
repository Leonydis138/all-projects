"""Regression tests for the CircleCI machine acceptance teardown check."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest


SCRIPT = (
    Path(__file__).resolve().parents[3]
    / "scripts"
    / "ci"
    / "omnis_worker_vm_acceptance.sh"
)
IMAGE_REF = "python@sha256:" + "0" * 64
CONTAINER_ID = "container-id-123"


def _write_fake_docker(tmp_path: Path) -> Path:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    inspect_path = tmp_path / "container-inspect.json"
    inspect_path.write_text(
        json.dumps(
            [
                {
                    "HostConfig": {
                        "NetworkMode": "none",
                        "ReadonlyRootfs": True,
                        "CapDrop": ["ALL"],
                        "SecurityOpt": ["no-new-privileges:true"],
                        "PidsLimit": 128,
                        "Memory": 1073741824,
                        "MemorySwap": 1073741824,
                        "NanoCpus": 1000000000,
                        "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=16m"},
                    },
                    "Config": {"Image": IMAGE_REF},
                }
            ]
        ),
        encoding="utf-8",
    )
    docker = fake_bin / "docker"
    docker.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
case "${1:-}" in
  info)
    if [[ "${FAKE_DOCKER_INFO_EXIT:-0}" != "0" ]]; then
      echo "simulated Docker info failure" >&2
      exit "${FAKE_DOCKER_INFO_EXIT}"
    fi
    exit 0
    ;;
  pull)
    if [[ "${FAKE_DOCKER_PULL_EXIT:-0}" != "0" ]]; then
      echo "simulated Docker image pull failure" >&2
      exit "${FAKE_DOCKER_PULL_EXIT}"
    fi
    exit 0
    ;;
  rm)
    exit 0
    ;;
  image)
    printf '%s\n' 'python@sha256:0000000000000000000000000000000000000000000000000000000000000000'
    ;;
  create)
    printf '%s\n' 'container-id-123'
    ;;
  inspect)
    cat "$DOCKER_INSPECT_JSON"
    ;;
  start)
    printf '%s\n' '{"capabilities_dropped":true,"no_new_privileges":true,"root_filesystem_read_only":true,"external_network_unreachable":true}'
    ;;
  ps)
    printf '%s' "${FAKE_DOCKER_PS_OUTPUT:-}"
    if [[ "${FAKE_DOCKER_PS_EXIT:-0}" != "0" ]]; then
      echo "simulated Docker daemon outage" >&2
      exit "${FAKE_DOCKER_PS_EXIT}"
    fi
    ;;
  *)
    echo "unexpected docker invocation: $*" >&2
    exit 90
    ;;
esac
""",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    return fake_bin


@pytest.mark.parametrize(
    ("ps_exit", "ps_output", "expected_teardown", "expected_exit"),
    [
        (0, "", "verified_removed", 0),
        (0, f"{CONTAINER_ID}\n", "failed", 1),
        (1, "", "verification_unavailable", 1),
    ],
)
def test_machine_acceptance_requires_successful_independent_teardown_check(
    tmp_path: Path, ps_exit: int, ps_output: str, expected_teardown: str, expected_exit: int
) -> None:
    fake_bin = _write_fake_docker(tmp_path)
    artifacts = tmp_path / "artifacts"
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
            "OMNIS_ACCEPTANCE_ARTIFACT_DIR": str(artifacts),
            "DOCKER_INSPECT_JSON": str(tmp_path / "container-inspect.json"),
            "FAKE_DOCKER_PS_EXIT": str(ps_exit),
            "FAKE_DOCKER_PS_OUTPUT": ps_output,
        }
    )

    result = subprocess.run(
        ["bash", str(SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    evidence = json.loads(
        (artifacts / "worker-vm-isolation-evidence.json").read_text(encoding="utf-8")
    )
    assert result.returncode == expected_exit, result.stdout + result.stderr
    assert evidence["container"]["teardown"] == expected_teardown
    assert evidence["exit_code"] == expected_exit

    if ps_exit:
        error = (artifacts / "container-removal-verification.stderr").read_text(
            encoding="utf-8"
        )
        assert "simulated Docker daemon outage" in error
    if ps_output:
        present = (artifacts / "container-removal-verification.txt").read_text(
            encoding="utf-8"
        )
        assert present == ps_output


@pytest.mark.parametrize(
    ("failure_env", "expected_message"),
    [
        ("FAKE_DOCKER_INFO_EXIT", "Docker daemon is unavailable"),
        ("FAKE_DOCKER_PULL_EXIT", "simulated Docker image pull failure"),
    ],
)
def test_machine_acceptance_records_preflight_failure_before_container_creation(
    tmp_path: Path, failure_env: str, expected_message: str
) -> None:
    fake_bin = _write_fake_docker(tmp_path)
    artifacts = tmp_path / "artifacts"
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
            "OMNIS_ACCEPTANCE_ARTIFACT_DIR": str(artifacts),
            "DOCKER_INSPECT_JSON": str(tmp_path / "container-inspect.json"),
            failure_env: "1",
        }
    )

    result = subprocess.run(
        ["bash", str(SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    evidence_path = artifacts / "worker-vm-isolation-evidence.json"
    assert evidence_path.is_file(), result.stdout + result.stderr
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert result.returncode == 1, result.stdout + result.stderr
    assert expected_message in result.stderr
    assert evidence["container"]["id"] == ""
    assert evidence["container"]["teardown"] == "container_not_created"
    assert evidence["exit_code"] == 1

