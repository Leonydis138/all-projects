from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from omnis.validation_vm_lifecycle import (
    DisposableAttemptVMLifecycle,
    ValidationVMLifecycleError,
)


class FakeProvisioner:
    def __init__(self, *, remains=False, fail_execute=False, fail_destroy=False):
        self.remains = remains
        self.fail_execute = fail_execute
        self.fail_destroy = fail_destroy
        self.created = []
        self.destroyed = []
        self.ready = []
        self.exists_checks = []

    def create(self, *, attempt_id, ttl_seconds):
        vm_id = "vm-" + attempt_id
        self.created.append((vm_id, ttl_seconds))
        created_at = datetime.now(timezone.utc)
        expires_at = created_at + timedelta(seconds=ttl_seconds)
        return {
            "vm_id": vm_id,
            "provider": "fake-provider",
            "created_at": created_at.isoformat(),
            "expires_at": expires_at.isoformat(),
        }

    def wait_ready(self, *, vm_id, timeout_seconds):
        self.ready.append((vm_id, timeout_seconds))

    def destroy(self, *, vm_id):
        self.destroyed.append(vm_id)
        if self.fail_destroy:
            raise RuntimeError("destroy failed")

    def exists(self, *, vm_id):
        self.exists_checks.append(vm_id)
        return self.remains


def test_attempt_vm_is_created_used_destroyed_and_evidenced():
    provisioner = FakeProvisioner()
    evidence = []
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=evidence.append,
        ttl_seconds=600,
    )
    attempt = str(uuid4())

    outcome = lifecycle.run(
        attempt_id=attempt,
        execute=lambda vm: {"vm_id": vm.vm_id, "attempt_id": vm.attempt_id},
    )

    assert outcome.state == "completed"
    assert outcome.result["attempt_id"] == attempt
    assert provisioner.created == [(f"vm-{attempt}", 600)]
    assert provisioner.ready[0][0] == f"vm-{attempt}"
    assert provisioner.destroyed == [f"vm-{attempt}"]
    assert evidence[0]["teardown"] == "verified_removed"


def test_attempt_vm_is_destroyed_when_execution_fails():
    provisioner = FakeProvisioner()
    evidence = []
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=evidence.append,
    )

    outcome = lifecycle.run(
        attempt_id=str(uuid4()),
        execute=lambda vm: (_ for _ in ()).throw(RuntimeError("worker crashed")),
    )

    assert outcome.state == "execution_failed"
    assert provisioner.destroyed
    assert evidence[0]["execution_error"] == "RuntimeError"
    assert evidence[0]["teardown"] == "verified_removed"


def test_teardown_must_be_independently_verified():
    provisioner = FakeProvisioner(remains=True)
    evidence = []
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=evidence.append,
    )

    with pytest.raises(ValidationVMLifecycleError, match="teardown was not verified"):
        lifecycle.run(attempt_id=str(uuid4()), execute=lambda vm: "ok")

    assert evidence[0]["teardown"] == "verification_failed"


def test_evidence_sink_failure_is_a_hard_failure():
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=FakeProvisioner(),
        record_evidence=lambda record: (_ for _ in ()).throw(RuntimeError("sink unavailable")),
    )

    with pytest.raises(ValidationVMLifecycleError, match="evidence could not be durably recorded"):
        lifecycle.run(attempt_id=str(uuid4()), execute=lambda vm: "ok")


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
def test_process_interrupt_still_tears_down_and_records_evidence(interrupt):
    provisioner = FakeProvisioner()
    evidence = []
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=evidence.append,
    )
    attempt = str(uuid4())

    def interrupt_execution(vm):
        raise interrupt("shutdown requested")

    with pytest.raises(interrupt, match="shutdown requested"):
        lifecycle.run(attempt_id=attempt, execute=interrupt_execution)

    assert provisioner.destroyed == [f"vm-{attempt}"]
    assert evidence[0]["attempt_id"] == attempt
    assert evidence[0]["execution_error"] == interrupt.__name__
    assert evidence[0]["teardown"] == "verified_removed"


def test_interrupt_with_failed_teardown_is_reported_as_lifecycle_failure():
    provisioner = FakeProvisioner(remains=True)
    evidence = []
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=evidence.append,
    )

    with pytest.raises(ValidationVMLifecycleError, match="teardown was not verified") as error:
        lifecycle.run(
            attempt_id=str(uuid4()),
            execute=lambda vm: (_ for _ in ()).throw(KeyboardInterrupt("shutdown")),
        )

    assert isinstance(error.value.__cause__, KeyboardInterrupt)
    assert evidence[0]["execution_error"] == "KeyboardInterrupt"
    assert evidence[0]["teardown"] == "verification_failed"


def test_noncanonical_attempt_id_is_rejected_before_provisioning():
    provisioner = FakeProvisioner()
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=lambda record: None,
    )

    with pytest.raises(ValidationVMLifecycleError, match="canonical UUID"):
        lifecycle.run(attempt_id="NOT-A-UUID", execute=lambda vm: None)

    assert provisioner.created == []



@pytest.mark.parametrize(
    ("remains", "expected_teardown", "should_raise"),
    [
        (False, "verified_removed", False),
        (True, "verification_failed", True),
    ],
)
def test_destroy_error_is_reconciled_with_independent_existence_check(
    remains, expected_teardown, should_raise
):
    provisioner = FakeProvisioner(remains=remains, fail_destroy=True)
    evidence = []
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=evidence.append,
    )
    attempt = str(uuid4())

    if should_raise:
        with pytest.raises(ValidationVMLifecycleError, match="teardown was not verified"):
            lifecycle.run(attempt_id=attempt, execute=lambda vm: "ok")
    else:
        outcome = lifecycle.run(attempt_id=attempt, execute=lambda vm: "ok")
        assert outcome.state == "completed"

    vm_id = f"vm-{attempt}"
    assert provisioner.destroyed == [vm_id]
    assert provisioner.exists_checks == [vm_id]
    assert evidence[0]["destroy_error"] == "RuntimeError"
    assert evidence[0]["teardown_verification_error"] is None
    assert evidence[0]["teardown"] == expected_teardown



@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
def test_provider_destroy_interrupt_still_verifies_and_records_evidence(interrupt):
    class InterruptingDestroyProvisioner(FakeProvisioner):
        def destroy(self, *, vm_id):
            self.destroyed.append(vm_id)
            raise interrupt("provider cleanup interrupted")

    provisioner = InterruptingDestroyProvisioner()
    evidence = []
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=evidence.append,
    )
    attempt = str(uuid4())

    with pytest.raises(interrupt, match="provider cleanup interrupted"):
        lifecycle.run(attempt_id=attempt, execute=lambda vm: "ok")

    vm_id = f"vm-{attempt}"
    assert provisioner.destroyed == [vm_id]
    assert provisioner.exists_checks == [vm_id]
    assert evidence[0]["destroy_error"] == interrupt.__name__
    assert evidence[0]["teardown"] == "verified_removed"


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
def test_provider_existence_interrupt_records_unverified_teardown(interrupt):
    class InterruptingExistsProvisioner(FakeProvisioner):
        def exists(self, *, vm_id):
            self.exists_checks.append(vm_id)
            raise interrupt("provider verification interrupted")

    provisioner = InterruptingExistsProvisioner()
    evidence = []
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=evidence.append,
    )

    with pytest.raises(ValidationVMLifecycleError, match="teardown was not verified") as error:
        lifecycle.run(attempt_id=str(uuid4()), execute=lambda vm: "ok")

    assert isinstance(error.value.__cause__, interrupt)
    assert len(provisioner.exists_checks) == 1
    assert evidence[0]["teardown_verification_error"] == interrupt.__name__
    assert evidence[0]["teardown"] == "verification_failed"


@pytest.mark.parametrize(
    "timestamp_changes",
    [
        {"created_at": None},
        {"expires_at": "not-a-timestamp"},
        {"created_at": "2026-12-02T10:00:00"},
        {"expires_at": "2026-12-02T10:15:00"},
    ],
)
def test_provider_timestamps_are_required_and_timezone_aware(timestamp_changes):
    class InvalidTimestampProvisioner(FakeProvisioner):
        def create(self, *, attempt_id, ttl_seconds):
            created = super().create(attempt_id=attempt_id, ttl_seconds=ttl_seconds)
            created.update(timestamp_changes)
            return created

    provisioner = InvalidTimestampProvisioner()
    evidence = []
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=evidence.append,
    )
    attempt = str(uuid4())

    outcome = lifecycle.run(attempt_id=attempt, execute=lambda vm: "must not execute")

    assert outcome.state == "execution_failed"
    assert outcome.evidence["execution_error"] == "ValidationVMLifecycleError"
    assert provisioner.destroyed == [f"vm-{attempt}"]
    assert provisioner.exists_checks == [f"vm-{attempt}"]
    if "created_at" in timestamp_changes:
        assert evidence[0]["created_at"] is None
    else:
        assert evidence[0]["created_at"] is not None
    if "expires_at" in timestamp_changes:
        assert evidence[0]["expires_at"] is None
    assert evidence[0]["provisioning_started_at"]
    assert evidence[0]["teardown"] == "verified_removed"


def test_provider_expiry_must_match_requested_ttl():
    class WrongTTLProvisioner(FakeProvisioner):
        def create(self, *, attempt_id, ttl_seconds):
            created = super().create(attempt_id=attempt_id, ttl_seconds=ttl_seconds)
            created["expires_at"] = (
                datetime.fromisoformat(created["created_at"]) + timedelta(seconds=ttl_seconds + 600)
            ).isoformat()
            return created

    provisioner = WrongTTLProvisioner()
    evidence = []
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=evidence.append,
        ttl_seconds=600,
    )
    attempt = str(uuid4())

    outcome = lifecycle.run(attempt_id=attempt, execute=lambda vm: "must not execute")

    assert outcome.state == "execution_failed"
    assert outcome.evidence["execution_error"] == "ValidationVMLifecycleError"
    assert provisioner.destroyed == [f"vm-{attempt}"]
    assert provisioner.exists_checks == [f"vm-{attempt}"]
    assert evidence[0]["expires_at"] is not None
    assert evidence[0]["teardown"] == "verified_removed"


def test_attempt_vm_uses_provider_reported_lifecycle_timestamps():
    provisioner = FakeProvisioner()
    evidence = []
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=evidence.append,
        ttl_seconds=600,
    )
    observed = {}

    def execute(vm):
        observed["created_at"] = vm.created_at
        observed["expires_at"] = vm.expires_at
        return "ok"

    outcome = lifecycle.run(attempt_id=str(uuid4()), execute=execute)

    assert outcome.state == "completed"
    assert observed["created_at"] == evidence[0]["created_at"]
    assert observed["expires_at"] == evidence[0]["expires_at"]
    assert evidence[0]["schema"] == "omnis.validation-attempt-vm-lifecycle.v2"
    assert evidence[0]["provisioning_started_at"]


def test_provider_expiry_must_be_after_creation():
    class ExpiredAtCreationProvisioner(FakeProvisioner):
        def create(self, *, attempt_id, ttl_seconds):
            created = super().create(attempt_id=attempt_id, ttl_seconds=ttl_seconds)
            created["expires_at"] = created["created_at"]
            return created

    provisioner = ExpiredAtCreationProvisioner()
    evidence = []
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=evidence.append,
        ttl_seconds=60,
    )
    attempt = str(uuid4())

    outcome = lifecycle.run(attempt_id=attempt, execute=lambda vm: "must not execute")

    assert outcome.state == "execution_failed"
    assert outcome.evidence["execution_error"] == "ValidationVMLifecycleError"
    assert provisioner.destroyed == [f"vm-{attempt}"]
    assert provisioner.exists_checks == [f"vm-{attempt}"]
    assert evidence[0]["created_at"] == evidence[0]["expires_at"]



def test_provider_expiry_already_elapsed_is_rejected_before_readiness():
    now = datetime.now(timezone.utc)

    class ExpiredProvisioner(FakeProvisioner):
        def create(self, *, attempt_id, ttl_seconds):
            created = super().create(attempt_id=attempt_id, ttl_seconds=ttl_seconds)
            created["created_at"] = (
                now - timedelta(seconds=ttl_seconds + 30)
            ).isoformat()
            created["expires_at"] = (now - timedelta(seconds=30)).isoformat()
            return created

    provisioner = ExpiredProvisioner()
    evidence = []
    executed = []
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=evidence.append,
        ttl_seconds=60,
    )
    attempt = str(uuid4())

    outcome = lifecycle.run(
        attempt_id=attempt,
        execute=lambda vm: executed.append(vm),
    )

    assert outcome.state == "execution_failed"
    assert outcome.evidence["execution_error"] == "ValidationVMLifecycleError"
    assert provisioner.ready == []
    assert executed == []
    assert provisioner.destroyed == [f"vm-{attempt}"]
    assert provisioner.exists_checks == [f"vm-{attempt}"]
    assert evidence[0]["teardown"] == "verified_removed"


def test_provider_expiry_during_readiness_prevents_worker_execution(monkeypatch):
    import omnis.validation_vm_lifecycle as lifecycle_module

    clock = [datetime(2030, 1, 1, tzinfo=timezone.utc)]

    class ControlledClock:
        @staticmethod
        def now(tz=None):
            return clock[0] if tz is not None else clock[0].replace(tzinfo=None)

        @staticmethod
        def fromisoformat(value):
            return datetime.fromisoformat(value)

    monkeypatch.setattr(lifecycle_module, "datetime", ControlledClock)

    class ExpiringDuringReadinessProvisioner(FakeProvisioner):
        def create(self, *, attempt_id, ttl_seconds):
            vm_id = "vm-" + attempt_id
            self.created.append((vm_id, ttl_seconds))
            created_at = clock[0] - timedelta(seconds=ttl_seconds)
            expires_at = clock[0] + timedelta(seconds=ttl_seconds)
            return {
                "vm_id": vm_id,
                "provider": "fake-provider",
                "created_at": created_at.isoformat(),
                "expires_at": expires_at.isoformat(),
            }

        def wait_ready(self, *, vm_id, timeout_seconds):
            super().wait_ready(vm_id=vm_id, timeout_seconds=timeout_seconds)
            clock[0] += timedelta(seconds=ttl_seconds_for_test + 1)

    ttl_seconds_for_test = 60
    provisioner = ExpiringDuringReadinessProvisioner()
    evidence = []
    executed = []
    lifecycle = DisposableAttemptVMLifecycle(
        provisioner=provisioner,
        record_evidence=evidence.append,
        ttl_seconds=ttl_seconds_for_test,
    )
    attempt = str(uuid4())

    outcome = lifecycle.run(
        attempt_id=attempt,
        execute=lambda vm: executed.append(vm),
    )

    assert outcome.state == "execution_failed"
    assert outcome.evidence["execution_error"] == "ValidationVMLifecycleError"
    assert len(provisioner.ready) == 1
    assert executed == []
    assert provisioner.destroyed == [f"vm-{attempt}"]
    assert provisioner.exists_checks == [f"vm-{attempt}"]
    assert evidence[0]["teardown"] == "verified_removed"
