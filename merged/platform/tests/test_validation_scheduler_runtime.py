"""Fail-closed construction tests for the isolated PostgreSQL scheduler runtime."""
from __future__ import annotations

import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from omnis.signed_validation_scheduler import ValidationDispatchIssuer
from omnis.validation_dispatch_orchestrator import ValidationDispatchOrchestrator
from omnis.circleci_pipeline_publisher import CircleCIPipelineDispatchPublisher
from omnis.validation_scheduler_runtime import (
    ValidationSchedulerRuntimeConfigurationError,
    build_validation_scheduler_from_env,
    build_validation_scheduler_service_from_env,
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
        "OMNIS_VALIDATION_SCHEDULER_DATABASE_URL": "postgresql://omnis_validation_scheduler_login:test-password@scheduler.invalid/omnis",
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
    assert runtime.ledger.dsn == "postgresql://omnis_validation_scheduler_login:test-password@scheduler.invalid/omnis"
    assert runtime.publisher.ledger is runtime.ledger
    assert runtime.issuer.allowed_repositories == frozenset({"owner/repository"})
    assert runtime.issuer.allowed_profiles["python-ci"]["image_digest"] == "sha256:" + "a" * 64
    assert set(runtime.issuer.trusted_worker_ids.values()) == {"worker-vm-17"}


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql://scheduler.invalid/omnis",
        "postgresql://omnis_app:password@scheduler.invalid/omnis",
        "postgresql://postgres:password@scheduler.invalid/omnis",
        "postgresql://omnis_validation_scheduler_login:password@/omnis",
        "postgresql://omnis_validation_scheduler_login:password@scheduler.invalid/",
        "not-a-postgresql-url",
    ],
)
def test_scheduler_rejects_dsn_without_dedicated_non_owner_role(dsn):
    env = configuration()
    env["OMNIS_VALIDATION_SCHEDULER_DATABASE_URL"] = dsn
    with pytest.raises(
        ValidationSchedulerRuntimeConfigurationError,
        match="non-owner omnis_validation_scheduler_login role",
    ):
        build_validation_scheduler_from_env(env)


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
    assert service.artifact_uploader is None


def test_complete_scheduler_service_wires_separate_artifact_upload_key(tmp_path):
    env = configuration()
    artifact_key = Ed25519PrivateKey.generate()
    artifact_seed = artifact_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    env["OMNIS_VALIDATION_ARTIFACT_ROOT"] = str(tmp_path / "private-artifacts")
    env["OMNIS_VALIDATION_SCHEDULER_ARTIFACT_BASE_URL"] = "https://artifacts.example"
    env["OMNIS_VALIDATION_SCHEDULER_ARTIFACT_PRIVATE_KEY_B64"] = (
        base64.urlsafe_b64encode(artifact_seed).decode("ascii").rstrip("=")
    )
    env["OMNIS_VALIDATION_SCHEDULER_ARTIFACT_SCHEDULER_ID"] = "scheduler-control-01"
    service = build_validation_scheduler_service_from_env(env)
    assert service.artifact_uploader is not None
    assert service.artifact_uploader.scheduler_id == "scheduler-control-01"
    assert service.artifact_uploader.key_id == key_id_for_public_key(public_key_bytes(artifact_key))


def test_complete_scheduler_service_rejects_partial_artifact_uploader_settings(tmp_path):
    env = configuration()
    env["OMNIS_VALIDATION_ARTIFACT_ROOT"] = str(tmp_path / "private-artifacts")
    env["OMNIS_VALIDATION_SCHEDULER_ARTIFACT_BASE_URL"] = "https://artifacts.example"
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="incomplete"):
        build_validation_scheduler_service_from_env(env)


def test_complete_scheduler_service_rejects_reused_manifest_signing_key(tmp_path):
    env = configuration()
    env["OMNIS_VALIDATION_ARTIFACT_ROOT"] = str(tmp_path / "private-artifacts")
    env["OMNIS_VALIDATION_SCHEDULER_ARTIFACT_BASE_URL"] = "https://artifacts.example"
    env["OMNIS_VALIDATION_SCHEDULER_ARTIFACT_PRIVATE_KEY_B64"] = env[
        "OMNIS_VALIDATION_SCHEDULER_PRIVATE_KEY_B64"
    ]
    env["OMNIS_VALIDATION_SCHEDULER_ARTIFACT_SCHEDULER_ID"] = "scheduler-control-01"
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="distinct"):
        build_validation_scheduler_service_from_env(env)



def circleci_configuration():
    env = configuration()
    env.update({
        "OMNIS_VALIDATION_SCHEDULER_CIRCLECI_ENABLED": "true",
        "OMNIS_CIRCLECI_PROJECT_ID": "00000000-0000-4000-8000-000000000101",
        "OMNIS_CIRCLECI_PROJECT_SLUG": "gh/owner/repository",
        "OMNIS_CIRCLECI_PIPELINE_DEFINITION_ID": "00000000-0000-4000-8000-000000000102",
        "OMNIS_CIRCLECI_CHECKOUT_SOURCE": "owner/repository",
        "OMNIS_CIRCLECI_CHECKOUT_REF": "refs/heads/main",
        "OMNIS_CIRCLECI_CONFIG_SOURCE": "owner/repository",
        "OMNIS_CIRCLECI_CONFIG_REF": "refs/heads/main",
        "OMNIS_CIRCLECI_API_TOKEN": "circleci-test-token",
        "OMNIS_VALIDATION_SCHEDULER_CIRCLECI_MACHINE_COST_ACK": "I_CONFIRMED_CIRCLECI_FREE_CREDITS",
        "OMNIS_CIRCLECI_TIMEOUT_SECONDS": "5",
    })
    return env


def test_scheduler_rejects_circleci_settings_when_feature_flag_is_disabled():
    env = configuration()
    env["OMNIS_CIRCLECI_API_TOKEN"] = "must-not-be-silently-ignored"
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="disabled"):
        build_validation_scheduler_from_env(env)


def test_scheduler_rejects_circleci_mode_without_all_pinned_settings():
    env = configuration()
    env["OMNIS_VALIDATION_SCHEDULER_CIRCLECI_ENABLED"] = "true"
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="CircleCI scheduler mode"):
        build_validation_scheduler_from_env(env)


def test_scheduler_builds_circleci_publisher_only_when_explicitly_enabled():
    runtime = build_validation_scheduler_from_env(circleci_configuration())
    assert isinstance(runtime.publisher, CircleCIPipelineDispatchPublisher)
    assert runtime.publisher.ledger is runtime.ledger
    assert runtime.publisher.trigger.project_slug == "gh/owner/repository"
    assert runtime.publisher.trigger.checkout_ref == "refs/heads/main"


def test_circleci_scheduler_requires_complete_artifact_upload_configuration(tmp_path):
    env = circleci_configuration()
    env["OMNIS_VALIDATION_ARTIFACT_ROOT"] = str(tmp_path / "private-artifacts")
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="requires the complete scheduler artifact uploader"):
        build_validation_scheduler_service_from_env(env)



def test_circleci_scheduler_mode_builds_only_with_separate_artifact_signing_key(tmp_path):
    env = circleci_configuration()
    artifact_key = Ed25519PrivateKey.generate()
    artifact_seed = artifact_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    env["OMNIS_VALIDATION_ARTIFACT_ROOT"] = str(tmp_path / "private-artifacts")
    env["OMNIS_VALIDATION_SCHEDULER_ARTIFACT_BASE_URL"] = "https://artifacts.example"
    env["OMNIS_VALIDATION_SCHEDULER_ARTIFACT_PRIVATE_KEY_B64"] = (
        base64.urlsafe_b64encode(artifact_seed).decode("ascii").rstrip("=")
    )
    env["OMNIS_VALIDATION_SCHEDULER_ARTIFACT_SCHEDULER_ID"] = "scheduler-control-01"
    service = build_validation_scheduler_service_from_env(env)
    assert isinstance(service.orchestrator.publisher, CircleCIPipelineDispatchPublisher)
    assert service.artifact_uploader is not None


def test_scheduler_rejects_circleci_mode_without_machine_cost_acknowledgement():
    env = circleci_configuration()
    env.pop("OMNIS_VALIDATION_SCHEDULER_CIRCLECI_MACHINE_COST_ACK")
    with pytest.raises(ValidationSchedulerRuntimeConfigurationError, match="CIRCLECI_MACHINE_COST_ACK"):
        build_validation_scheduler_from_env(env)
