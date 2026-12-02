"""Static contract tests for CircleCI machine-acceptance teardown retention."""
from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / ".circleci" / "config.yml"
PROBE_SCRIPT = ROOT / "scripts" / "ci" / "omnis_worker_vm_acceptance.sh"


def _machine_acceptance_job() -> str:
    config = CONFIG.read_text(encoding="utf-8")
    start = config.index("  omnis-worker-vm-acceptance:")
    end = config.find("\n  omnis-improvement-inspection:", start)
    if end < 0:
        end = len(config)
    return config[start:end]


def test_machine_acceptance_artifacts_are_collected_from_job_teardown() -> None:
    job = _machine_acceptance_job()
    match = re.search(
        r"(?ms)^      - run:\n(?P<step>.*?)(?=^      - run:|\Z)",
        job,
    )
    assert match is not None, "machine acceptance must register a run-step teardown"
    first_step = match.group("step")

    assert "name: Prepare machine acceptance evidence retention" in first_step
    assert "teardown:" in first_step
    assert "scripts/ci/validate_omnis_worker_vm_evidence.py" in first_step
    assert "evidence-validation.log" in first_step
    assert "evidence-validation-status.txt" in first_step
    assert first_step.index("Validate and record machine acceptance evidence") < first_step.index(
        "store_artifacts:"
    )
    assert "path: /tmp/omnis-worker-acceptance" in first_step
    assert "destination: omnis-worker-vm-acceptance" in first_step

    # The teardown is registered before any identity/probe step can fail or be canceled.
    assert job.index("teardown:") < job.index("name: Record machine-job execution identity")
    assert job.index("teardown:") < job.index("name: Run isolated-container acceptance probe")
    assert job.count("store_artifacts:") == 1


def test_docker_runtime_preflight_is_owned_by_the_trapped_probe_script() -> None:
    job = _machine_acceptance_job()
    first_step = re.search(
        r"(?ms)^      - run:\n(?P<step>.*?)(?=^      - run:|\Z)",
        job,
    )
    assert first_step is not None
    assert "docker version" not in first_step.group("step")
    assert "docker info" not in first_step.group("step")

    probe = PROBE_SCRIPT.read_text(encoding="utf-8")
    trap_position = probe.index("trap cleanup EXIT")
    assert trap_position < probe.index("command -v docker")
    assert trap_position < probe.index("docker info")


def test_machine_acceptance_requires_explicit_opt_in() -> None:
    config = CONFIG.read_text(encoding="utf-8")

    assert re.search(
        r"(?m)^  run_omnis_worker_vm_acceptance:\\n    type: boolean\\n    default: false$",
        config,
    ), "machine acceptance must remain disabled unless explicitly requested"

    assert re.search(
        r"(?m)^  omnis-worker-vm-acceptance:\\n"
        r"    when: << pipeline.parameters.run_omnis_worker_vm_acceptance >>\\n"
        r"    jobs:\\n"
        r"      - omnis-worker-vm-acceptance$",
        config,
    ), "machine acceptance workflow must be gated by the explicit opt-in parameter"
