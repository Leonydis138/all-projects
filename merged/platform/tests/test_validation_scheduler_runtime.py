"""Fail-closed construction tests for the isolated PostgreSQL scheduler runtime."""
from __future__ import annotations

import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from omnis.signed_validation_scheduler import ValidationDispatchIssuer
from omnis.validation_dispatch_orchestrator import ValidationDispatchOrchestrator
from omnis.validation_scheduler_runtime import (
    ValidationSchedulerRuntimeConfigurationError,
    build_validation_scheduler_from_env,
    build_validation_scheduler_service_from_env,
    build_validation_queue_consumer_from_env,
)
from omnis.validation_protocol import key_id_for_public_key, public_key_bytes


def configuration():
    scheduler_key = Ed25519PrivateKey.generate()
    worker_key = Ed25519PrivateKey.generate()
    scheduler_seed = scheduler_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    worker_id = "worker-vm-17"
    worker_key_id = key_id_for_public_key(public_key_bytes(worker_key))
    return {
        "OMNIS_VALIDATION_SCHEDULER_ENABLED": "true",
        "OMNIS_VALIDATION_SCHEDULER_DATABASE_URL": "postgresql://scheduler.invalid/omnis",
        "OMNIS_VALIDATION_SCHEDULER_PRINCIPAL_ID": "00000000-0000-4000-8000-000000000017",
        "OMNIS_VALIDATION_SCHEDULER_PRIVATE_KEY_B64": base64.urlsafe_b64encode(scheduler_seed).decode("ascii").rstrip("="),
        "OMNIS_VALIDATION_SCHEDULER_ALLOWED_PROFILES_JSON": (
            '{"python-ci":{"profile_version":"1.0.0",'
            '"image_digest":"sha256:' + "a" * 64 + '",'
            '"command_sha256":"' + "b" * 64 + '"}}'
        ),
        "OMNIS_VALIDATION_SCHEDULER_ALLOWED_REPOSITORIES_JSON": '["owner/repository"]',
        "OMNIS_VALIDATION_SCHEDULER_WORKER_IDS_JSON": (
            '{"' + worker_key_id + '":"' + worker_id + '"}'
        ),
    }


def test_scheduler_is_disabled_without_explicit_configuration():
    assert build_validation_scheduler_from_env({}) is None


def test_scheduler_rejects_configuration_without_enable_flag():
    env = configuration()
    env.pop("OMNIS_VALIDATION_SCHEDULER_ENABLED")
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="missing its enable flag"):
        build_validation_scheduler_from_env(env)


def test_scheduler_rejects_partial_enabled_configuration():
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="required settings"):
        build_validation_scheduler_from_env({"OMNIS_VALIDATION_SCHEDULER_ENABLED": "true"})


def test_scheduler_builds_trusted_issuer_ledger_and_tenant_scoped_publisher():
    runtime = build_validation_scheduler_from_env(configuration())
    assert isinstance(runtime, ValidationDispatchOrchestrator)
    assert isinstance(runtime.issuer, ValidationDispatchIssuer)
    assert runtime.ledger.dsn == "postgresql://scheduler.invalid/omnis"
    assert runtime.publisher.ledger is runtime.ledger
    assert runtime.issuer.allowed_repositories == frozenset({"owner/repository"})
    assert runtime.issuer.allowed_profiles["python-ci"]["image_digest"] == "sha256:" + "a" * 64
    assert set(runtime.issuer.trusted_worker_ids.values()) == {"worker-vm-17"}


def test_scheduler_rejects_noncanonical_private_key():
    env = configuration()
    env["OMNIS_VALIDATION_SCHEDULER_PRIVATE_KEY_B64"] = base64.urlsafe_b64encode(b"x" * 31).decode("ascii").rstrip("=")
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="base64url"):
        build_validation_scheduler_from_env(env)


def test_scheduler_rejects_extra_profile_fields():
    env = configuration()
    env["OMNIS_VALIDATION_SCHEDULER_ALLOWED_PROFILES_JSON"] = (
        '{"python-ci":{"profile_version":"1.0.0","image_digest":"sha256:' + "a" * 64
        + '","command_sha256":"' + "b" * 64 + '","command":"untrusted"}}'
    )
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="exactly"):
        build_validation_scheduler_from_env(env)


def test_scheduler_rejects_duplicate_worker_identity_mapping():
    env = configuration()
    worker_ids = __import__("json").loads(env["OMNIS_VALIDATION_SCHEDULER_WORKER_IDS_JSON"])
    key_id = next(iter(worker_ids))
    worker_ids[key_id] = "worker-vm-17"
    worker_ids["f" * 64] = "worker-vm-17"
    env["OMNIS_VALIDATION_SCHEDULER_WORKER_IDS_JSON"] = __import__("json").dumps(worker_ids)
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="unique"):
        build_validation_scheduler_from_env(env)


def test_scheduler_rejects_duplicate_json_object_keys():
    env = configuration()
    env["OMNIS_VALIDATION_SCHEDULER_ALLOWED_PROFILES_JSON"] = (
        '{"python-ci":{"profile_version":"1.0.0","image_digest":"sha256:' + "a" * 64
        + '","command_sha256":"' + "b" * 64 + '"},'
        '"python-ci":{"profile_version":"2.0.0","image_digest":"sha256:' + "c" * 64
        + '","command_sha256":"' + "d" * 64 + '"}}'
    )
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="duplicate keys"):
        build_validation_scheduler_from_env(env)


def test_complete_scheduler_service_requires_private_artifact_root(tmp_path):
    env = configuration()
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="ARTIFACT_ROOT"):
        build_validation_scheduler_service_from_env(env)
    env["OMNIS_VALIDATION_ARTIFACT_ROOT"] = str(tmp_path / "private-artifacts")
    service = build_validation_scheduler_service_from_env(env)
    assert service.job_store.dsn == env["OMNIS_VALIDATION_SCHEDULER_DATABASE_URL"]
    assert service.repository_intake.allowed_repositories == frozenset({"owner/repository"})
    assert service.artifact_store.root == (tmp_path / "private-artifacts").resolve()
    assert service.orchestrator.publisher.ledger is service.orchestrator.ledger


def test_queue_consumer_runtime_is_opt_in_and_requires_complete_configuration(tmp_path):
    class Transport:
        worker_id = "worker-vm-17"

        def execute(self, *, queue_message, artifact):
            return {"attempt_id": queue_message["attempt_id"]}

    assert build_validation_queue_consumer_from_env(Transport(), {}) is None
    env = {
        "OMNIS_VALIDATION_CONSUMER_ENABLED": "true",
        "OMNIS_VALIDATION_CONSUMER_DATABASE_URL": "postgresql://consumer.invalid/omnis",
        "OMNIS_VALIDATION_CONSUMER_TENANT_ID": "00000000-0000-4000-8000-000000000001",
        "OMNIS_VALIDATION_CONSUMER_PRINCIPAL_ID": "00000000-0000-4000-8000-000000000002",
        "OMNIS_VALIDATION_CONSUMER_ID": "consumer-1",
        "OMNIS_VALIDATION_CONSUMER_WORKER_ID": "worker-vm-17",
        "OMNIS_VALIDATION_ARTIFACT_ROOT": str(tmp_path / "artifacts"),
    }
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="incomplete"):
        build_validation_queue_consumer_from_env(Transport(), {
            "OMNIS_VALIDATION_CONSUMER_ENABLED": "true"
        })
    consumer = build_validation_queue_consumer_from_env(Transport(), env)
    assert consumer.worker_id == "worker-vm-17"
    assert consumer.consumer_id == "consumer-1"
    assert consumer.queue.tenant_id == env["OMNIS_VALIDATION_CONSUMER_TENANT_ID"]
    assert consumer.queue.principal_id == env["OMNIS_VALIDATION_CONSUMER_PRINCIPAL_ID"]
    assert consumer.lease_seconds == 120


def test_queue_consumer_runtime_rejects_transport_identity_mismatch(tmp_path):
    class Transport:
        worker_id = "other-worker"

        def execute(self, *, queue_message, artifact):
            return {}

    env = {
        "OMNIS_VALIDATION_CONSUMER_ENABLED": "true",
        "OMNIS_VALIDATION_CONSUMER_DATABASE_URL": "postgresql://consumer.invalid/omnis",
        "OMNIS_VALIDATION_CONSUMER_TENANT_ID": "00000000-0000-4000-8000-000000000001",
        "OMNIS_VALIDATION_CONSUMER_PRINCIPAL_ID": "00000000-0000-4000-8000-000000000002",
        "OMNIS_VALIDATION_CONSUMER_ID": "consumer-1",
        "OMNIS_VALIDATION_CONSUMER_WORKER_ID": "worker-vm-17",
        "OMNIS_VALIDATION_ARTIFACT_ROOT": str(tmp_path / "artifacts"),
    }
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="identity"):
        build_validation_queue_consumer_from_env(Transport(), env)
