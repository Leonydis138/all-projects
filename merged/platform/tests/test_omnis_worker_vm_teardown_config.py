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


def test_machine_acceptance_requires_run_and_cost_confirmation() -> None:
    config = CONFIG.read_text(encoding="utf-8")

    assert "  run_omnis_worker_vm_acceptance:\\n    type: boolean\\n    default: false" in config
    assert (
        "  confirm_omnis_worker_vm_costs:\\n"
        "    type: enum\\n"
        "    enum: [\\"not-confirmed\\", \\"I_CONFIRMED_CIRCLECI_FREE_CREDITS\\"]\\n"
        "    default: \\"not-confirmed\\""
    ) in config
    assert (
        "when:\\n      and:\\n"
        "        - equal: [ api, << pipeline.trigger.type >> ]\\n"
        "        - << pipeline.parameters.run_omnis_worker_vm_acceptance >>\\n"
        "        - equal: [ I_CONFIRMED_CIRCLECI_FREE_CREDITS, << pipeline.parameters.confirm_omnis_worker_vm_costs >> ]"
    ) in config, "machine acceptance must require an API trigger, run opt-in, and exact free-credit acknowledgement"


def test_digitalocean_acceptance_requires_run_and_cost_confirmation() -> None:
    config = CONFIG.read_text(encoding="utf-8")

    assert "  run_omnis_digitalocean_worker_acceptance:\\n    type: boolean\\n    default: false" in config
    assert (
        "  confirm_omnis_digitalocean_worker_costs:\\n"
        "    type: enum\\n"
        "    enum: [\\"not-confirmed\\", \\"I_APPROVE_DIGITALOCEAN_TEST_SPEND\\"]\\n"
        "    default: \\"not-confirmed\\""
    ) in config
    assert (
        "when:\\n      and:\\n"
        "        - equal: [ api, << pipeline.trigger.type >> ]\\n"
        "        - << pipeline.parameters.run_omnis_digitalocean_worker_acceptance >>\\n"
        "        - equal: [ I_APPROVE_DIGITALOCEAN_TEST_SPEND, << pipeline.parameters.confirm_omnis_digitalocean_worker_costs >> ]"
    ) in config, "DigitalOcean acceptance must require an API trigger, run opt-in, and exact spend acknowledgement"
