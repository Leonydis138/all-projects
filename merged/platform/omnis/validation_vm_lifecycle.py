"""Provider-neutral disposable VM lifecycle for one OMNIS attempt.

A provider adapter must create a fresh VM with a provider-enforced TTL, wait
for readiness, and destroy/query the exact VM ID. Teardown includes the VM's
boot volume, attached VNIC/NSG resources, and attempt-scoped secret objects;
a terminated instance with a retained boot volume is not complete teardown.
This module enforces the application lifecycle and emits an evidence record;
it does not supply a cloud-provider implementation or prove a deployed policy.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
from uuid import UUID


class ValidationVMLifecycleError(RuntimeError):
    """An attempt VM could not be provisioned or proven destroyed."""


@dataclass(frozen=True, slots=True)
class AttemptVM:
    vm_id: str
    attempt_id: str
    provider: str
    created_at: str
    expires_at: str


@dataclass(frozen=True, slots=True)
class AttemptVMOutcome:
    attempt_id: str
    state: str
    result: Any
    evidence: Mapping[str, Any]


class DisposableAttemptVMLifecycle:
    """Provision, run, and verify teardown for exactly one attempt.

    The provisioner contract is:
      create(attempt_id=..., ttl_seconds=...) -> mapping with vm_id, provider,
        and provider-reported, timezone-aware created_at/expires_at timestamps
      wait_ready(vm_id=..., timeout_seconds=...)
      destroy(vm_id=...) deletes the instance and every attempt-scoped resource
        (boot volume, VNIC/NSG, temporary secrets, and provider-side artifacts)
      exists(vm_id=...) -> bool, true while the instance OR any attempt-scoped
        resource remains

    record_evidence(record) must durably append the immutable lifecycle record
    to an operator-controlled audit/evidence sink. Provider TTL and a reaper
    must clean up the instance and all attached resources outside this process,
    so a worker/provisioner crash cannot leak compute or storage indefinitely.
    """

    def __init__(
        self,
        *,
        provisioner: Any,
        record_evidence: Callable[[Mapping[str, Any]], Any],
        ttl_seconds: int = 900,
        ready_timeout_seconds: int = 180,
    ) -> None:
        for method in ("create", "wait_ready", "destroy", "exists"):
            if not callable(getattr(provisioner, method, None)):
                raise ValueError(f"VM provisioner must implement {method}")
        if not callable(record_evidence):
            raise ValueError("record_evidence must be callable")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 60 <= ttl_seconds <= 3600:
            raise ValueError("ttl_seconds must be between 60 and 3600")
        if isinstance(ready_timeout_seconds, bool) or not isinstance(ready_timeout_seconds, int) or not 10 <= ready_timeout_seconds <= 600:
            raise ValueError("ready_timeout_seconds must be between 10 and 600")
        self.provisioner = provisioner
        self.record_evidence = record_evidence
        self.ttl_seconds = ttl_seconds
        self.ready_timeout_seconds = ready_timeout_seconds

    @staticmethod
    def _attempt_id(value: str) -> str:
        try:
            canonical = str(UUID(value))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValidationVMLifecycleError("attempt_id must be a canonical UUID") from exc
        if canonical != value:
            raise ValidationVMLifecycleError("attempt_id must be a canonical UUID")
        return canonical

    @staticmethod
    def _provider_timestamp(value: Any, name: str) -> datetime:
        if not isinstance(value, str) or not value:
            raise ValidationVMLifecycleError(f"VM provisioner must return provider-reported {name}")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValidationVMLifecycleError(f"VM provisioner returned an invalid {name}") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValidationVMLifecycleError(f"VM provisioner returned a timezone-naive {name}")
        return parsed.astimezone(timezone.utc)

    @staticmethod
    def _require_unexpired(expires_at: datetime) -> None:
        if expires_at <= datetime.now(timezone.utc):
            raise ValidationVMLifecycleError(
                "provider-reported VM expiry has already elapsed"
            )

    def run(self, *, attempt_id: str, execute: Callable[[AttemptVM], Any]) -> AttemptVMOutcome:
        attempt = self._attempt_id(attempt_id)
        if not callable(execute):
            raise ValueError("execute callback must be callable")
        started = datetime.now(timezone.utc)
        provider_created_at = None
        provider_expires_at = None
        vm_id = None
        provider = "unknown"
        result = None
        execution_error = None
        fatal_exception: BaseException | None = None
        teardown = "not_created"
        destroy_error = None
        teardown_verification_error = None
        ready = False
        try:
            created = self.provisioner.create(
                attempt_id=attempt, ttl_seconds=self.ttl_seconds
            )
            if not isinstance(created, Mapping):
                raise ValidationVMLifecycleError("VM provisioner returned malformed metadata")
            vm_id = created.get("vm_id")
            provider = created.get("provider", "unknown")
            if not isinstance(vm_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", vm_id):
                raise ValidationVMLifecycleError("VM provisioner returned an invalid VM identity")
            if not isinstance(provider, str) or not 1 <= len(provider) <= 80:
                raise ValidationVMLifecycleError("VM provider identity is invalid")
            provider_created_at = self._provider_timestamp(created.get("created_at"), "created_at")
            provider_expires_at = self._provider_timestamp(created.get("expires_at"), "expires_at")
            provider_ttl = (provider_expires_at - provider_created_at).total_seconds()
            ttl_tolerance = min(60, self.ttl_seconds * 0.05)
            if provider_ttl <= 0 or abs(provider_ttl - self.ttl_seconds) > ttl_tolerance:
                raise ValidationVMLifecycleError(
                    "provider-reported VM expiry does not match the requested positive TTL"
                )
            self._require_unexpired(provider_expires_at)
            self.provisioner.wait_ready(
                vm_id=vm_id, timeout_seconds=self.ready_timeout_seconds
            )
            # Readiness can consume the remaining provider TTL. Never start
            # worker execution if the provider-reported expiry elapsed while
            # the VM was becoming ready.
            self._require_unexpired(provider_expires_at)
            ready = True
            vm = AttemptVM(
                vm_id=vm_id,
                attempt_id=attempt,
                provider=provider,
                created_at=provider_created_at.isoformat(),
                expires_at=provider_expires_at.isoformat(),
            )
            result = execute(vm)
        except Exception as exc:
            execution_error = type(exc).__name__
        except BaseException as exc:
            # KeyboardInterrupt/SystemExit/GeneratorExit must not bypass the
            # evidence sink. Preserve the original exception for re-raise only
            # after teardown and durable evidence have both been attempted.
            execution_error = type(exc).__name__
            fatal_exception = exc
        finally:
            if vm_id is not None:
                # A failed delete response is ambiguous: the provider may have
                # completed deletion before the response was lost. Always make
                # an independent lookup before deciding whether the VM remains.
                try:
                    self.provisioner.destroy(vm_id=vm_id)
                except BaseException as exc:
                    # Even process-level interruptions from provider cleanup
                    # must not skip the independent lookup or evidence sink.
                    destroy_error = type(exc).__name__
                    if not isinstance(exc, Exception) and fatal_exception is None:
                        fatal_exception = exc
                try:
                    still_exists = self.provisioner.exists(vm_id=vm_id)
                    teardown = "verified_removed" if still_exists is False else "verification_failed"
                except BaseException as exc:
                    teardown_verification_error = type(exc).__name__
                    teardown = "verification_failed"
                    if not isinstance(exc, Exception) and fatal_exception is None:
                        fatal_exception = exc

        completed = datetime.now(timezone.utc)
        evidence = {
            "schema": "omnis.validation-attempt-vm-lifecycle.v2",
            "attempt_id": attempt,
            "provider": provider,
            "vm_id": vm_id,
            "provisioning_started_at": started.isoformat(),
            "created_at": provider_created_at.isoformat() if provider_created_at else None,
            "expires_at": provider_expires_at.isoformat() if provider_expires_at else None,
            "completed_at": completed.isoformat(),
            "ttl_seconds": self.ttl_seconds,
            "ready": ready,
            "teardown": teardown,
            "execution_error": execution_error,
            "destroy_error": destroy_error,
            "teardown_verification_error": teardown_verification_error,
        }
        try:
            self.record_evidence(evidence)
        except Exception as exc:
            raise ValidationVMLifecycleError(
                "VM lifecycle evidence could not be durably recorded"
            ) from (fatal_exception or exc)

        if teardown not in {"verified_removed", "not_created"}:
            error = ValidationVMLifecycleError("attempt VM teardown was not verified")
            if fatal_exception is not None:
                raise error from fatal_exception
            raise error
        if fatal_exception is not None:
            raise fatal_exception
        if execution_error is not None:
            return AttemptVMOutcome(attempt, "execution_failed", None, evidence)
        return AttemptVMOutcome(attempt, "completed", result, evidence)
