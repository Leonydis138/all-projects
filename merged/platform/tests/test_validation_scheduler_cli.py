from __future__ import annotations

import io
import json

from omnis.validation_scheduler_cli import main


class FakeScheduler:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or {
            "attempt_id": "attempt-safe",
            "dispatch_id": "dispatch-safe",
            "state": "published",
            "worker_id": "worker-a",
            "profile_id": "profile-a",
            "artifact_id": "artifact-safe",
            "manifest": "DO_NOT_PRINT_MANIFEST",
            "credential": "DO_NOT_PRINT_CREDENTIAL",
        }

    def dispatch_job(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


def test_check_command_validates_configuration_without_dispatch():
    stdout, stderr = io.StringIO(), io.StringIO()
    service = FakeScheduler()
    code = main(
        ["check"],
        environ={"OMNIS_VALIDATION_SCHEDULER_CIRCLECI_ENABLED": "false"},
        service_builder=lambda _env: service,
        stdout=stdout,
        stderr=stderr,
    )
    assert code == 0
    assert json.loads(stdout.getvalue()) == {
        "scheduler_configured": True,
        "circleci_enabled": False,
    }
    assert not service.calls
    assert not stderr.getvalue()


def test_dispatch_requires_explicit_confirmation_before_loading_scheduler():
    called = []
    stderr = io.StringIO()
    code = main(
        [
            "dispatch",
            "--tenant-id", "tenant",
            "--principal-id", "principal",
            "--job-id", "job",
            "--worker-id", "worker-a",
            "--profile-id", "profile-a",
        ],
        service_builder=lambda _env: called.append(True),
        stderr=stderr,
    )
    assert code == 2
    assert not called
    assert "--confirm-dispatch" in stderr.getvalue()


def test_circleci_dispatch_requires_free_credit_confirmation():
    called = []
    stderr = io.StringIO()
    code = main(
        [
            "dispatch",
            "--tenant-id", "tenant",
            "--principal-id", "principal",
            "--job-id", "job",
            "--worker-id", "worker-a",
            "--profile-id", "profile-a",
            "--confirm-dispatch",
        ],
        environ={"OMNIS_VALIDATION_SCHEDULER_CIRCLECI_ENABLED": "true"},
        service_builder=lambda _env: called.append(True),
        stderr=stderr,
    )
    assert code == 2
    assert not called
    assert "--confirm-circleci-free-credits" in stderr.getvalue()


def test_dispatch_passes_scoped_ids_and_emits_only_safe_result_fields():
    stdout, stderr = io.StringIO(), io.StringIO()
    service = FakeScheduler()
    code = main(
        [
            "dispatch",
            "--tenant-id", "00000000-0000-0000-0000-000000000001",
            "--principal-id", "00000000-0000-0000-0000-000000000002",
            "--job-id", "00000000-0000-0000-0000-000000000003",
            "--worker-id", "worker-a",
            "--profile-id", "profile-a",
            "--lifetime-seconds", "120",
            "--confirm-dispatch",
            "--confirm-queue-consumer-available",
        ],
        environ={"OMNIS_VALIDATION_SCHEDULER_CIRCLECI_ENABLED": "false"},
        service_builder=lambda _env: service,
        stdout=stdout,
        stderr=stderr,
    )
    assert code == 0
    assert service.calls == [{
        "tenant_id": "00000000-0000-0000-0000-000000000001",
        "principal_id": "00000000-0000-0000-0000-000000000002",
        "job_id": "00000000-0000-0000-0000-000000000003",
        "worker_id": "worker-a",
        "profile_id": "profile-a",
        "lifetime_seconds": 120,
    }]
    output = stdout.getvalue()
    payload = json.loads(output)
    assert payload["state"] == "published"
    assert "manifest" not in payload
    assert "credential" not in payload
    assert "DO_NOT_PRINT" not in output
    assert not stderr.getvalue()


def test_postgres_queue_dispatch_requires_consumer_confirmation():
    called = []
    stderr = io.StringIO()
    code = main(
        [
            "dispatch",
            "--tenant-id", "tenant",
            "--principal-id", "principal",
            "--job-id", "job",
            "--worker-id", "worker-a",
            "--profile-id", "profile-a",
            "--confirm-dispatch",
        ],
        environ={"OMNIS_VALIDATION_SCHEDULER_CIRCLECI_ENABLED": "false"},
        service_builder=lambda _env: called.append(True),
        stderr=stderr,
    )
    assert code == 2
    assert not called
    assert "--confirm-queue-consumer-available" in stderr.getvalue()
