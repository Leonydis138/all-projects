from __future__ import annotations

import base64
import hashlib
import json
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

from omnis.signed_validation_worker import command_vector_sha256
from omnis.validation_worker import ValidationPolicy
from omnis.validation_worker_consumer_runtime import (
    ValidationConsumerRuntimeConfigurationError,
    build_validation_queue_consumer_from_env,
)
from omnis.validation_worker_https import WorkerHTTPSConfigurationError, WorkerHTTPSControlPlaneClient


def _seed(key):
    return base64.urlsafe_b64encode(key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )).decode().rstrip("=")


def test_consumer_runtime_is_disabled_by_default():
    assert build_validation_queue_consumer_from_env({}) is None


def test_partial_configuration_cannot_silently_enable_consumer():
    with pytest.raises(ValidationConsumerRuntimeConfigurationError, match="missing its enable flag"):
        build_validation_queue_consumer_from_env({
            "OMNIS_VALIDATION_CONSUMER_DATABASE_URL": "postgresql://omnis_validation_queue_consumer_login@db/omnis",
        })


def test_consumer_runtime_rejects_general_application_database_role():
    env = {
        "OMNIS_VALIDATION_CONSUMER_ENABLED": "true",
        "OMNIS_VALIDATION_CONSUMER_DATABASE_URL": "postgresql://omnis_app:secret@db/omnis",
    }
    with pytest.raises(ValidationConsumerRuntimeConfigurationError, match="non-owner omnis_validation_queue_consumer_login"):
        build_validation_queue_consumer_from_env(env)


def test_consumer_runtime_rejects_noncanonical_worker_key_mapping():
    key = Ed25519PrivateKey.generate()
    from omnis.validation_protocol import key_id_for_public_key, public_key_bytes
    key_id = key_id_for_public_key(public_key_bytes(key))
    scheduler_key = Ed25519PrivateKey.generate()
    scheduler_public = public_key_bytes(scheduler_key)
    scheduler_id = key_id_for_public_key(scheduler_public)
    image_digest = "sha256:" + "a" * 64
    commands = [["python", "-m", "pytest", "-q"]]
    policy = ValidationPolicy(
        "python-ci",
        "ghcr.io/example/omnis-validator@" + image_digest,
        (tuple(commands[0]),),
    )
    profile = {
        "profile_version": "1.0.0",
        "image_digest": image_digest,
        "command_sha256": command_vector_sha256(policy),
        "image_repository": "ghcr.io/example/omnis-validator",
        "commands": commands,
    }
    # The worker key must be explicitly provisioned to this worker identity.
    env = {
        "OMNIS_VALIDATION_CONSUMER_ENABLED": "true",
        "OMNIS_VALIDATION_CONSUMER_DATABASE_URL": "postgresql://omnis_validation_queue_consumer_login@db/omnis",
        "OMNIS_VALIDATION_CONSUMER_TENANT_ID": str(uuid4()),
        "OMNIS_VALIDATION_CONSUMER_PRINCIPAL_ID": str(uuid4()),
        "OMNIS_VALIDATION_CONSUMER_WORKER_ID": "worker-01",
        "OMNIS_VALIDATION_CONSUMER_ID": "consumer-01",
        "OMNIS_VALIDATION_CONSUMER_ARTIFACT_ROOT": "/tmp/omnis-test-artifacts",
        "OMNIS_VALIDATION_CONSUMER_CLAIM_URL": "https://control.example/v1/internal/validation/dispatch/claim",
        "OMNIS_VALIDATION_CONSUMER_RESULT_URL": "https://control.example/v1/internal/validation/results",
        "OMNIS_VALIDATION_CONSUMER_ARTIFACT_BASE_URL": "https://artifacts.example",
        "OMNIS_VALIDATION_CONSUMER_CLAIM_CREDENTIAL_PRIVATE_KEY_B64": _seed(Ed25519PrivateKey.generate()),
        "OMNIS_VALIDATION_CONSUMER_RESULT_CREDENTIAL_PRIVATE_KEY_B64": _seed(Ed25519PrivateKey.generate()),
        "OMNIS_VALIDATION_CONSUMER_ARTIFACT_CREDENTIAL_PRIVATE_KEY_B64": _seed(Ed25519PrivateKey.generate()),
        "OMNIS_VALIDATION_CONSUMER_RESULT_SIGNING_PRIVATE_KEY_B64": _seed(key),
        "OMNIS_VALIDATION_CONSUMER_SCHEDULER_PUBLIC_KEYS_JSON": json.dumps({
            scheduler_id: base64.urlsafe_b64encode(scheduler_public).decode().rstrip("=")
        }),
        "OMNIS_VALIDATION_CONSUMER_RESULT_WORKER_IDS_JSON": json.dumps({key_id: "another-worker"}),
        "OMNIS_VALIDATION_CONSUMER_PROFILES_JSON": json.dumps({"python-ci": profile}),
    }
    with pytest.raises(ValidationConsumerRuntimeConfigurationError, match="not provisioned for this worker identity"):
        build_validation_queue_consumer_from_env(env)


def test_https_control_plane_rejects_plain_http_and_url_credentials():
    with pytest.raises(WorkerHTTPSConfigurationError, match="HTTPS"):
        WorkerHTTPSControlPlaneClient(
            claim_url="http://control.example/claim",
            result_url="https://control.example/result",
        )
    with pytest.raises(WorkerHTTPSConfigurationError, match="user-info"):
        WorkerHTTPSControlPlaneClient(
            claim_url="https://user:pass@control.example/claim",
            result_url="https://control.example/result",
        )


def test_consumer_runtime_rejects_queue_dsn_without_full_tls_verification():
    with pytest.raises(
        ValidationConsumerRuntimeConfigurationError,
        match="sslmode=verify-full",
    ):
        build_validation_queue_consumer_from_env({
            "OMNIS_VALIDATION_CONSUMER_ENABLED": "true",
            "OMNIS_VALIDATION_CONSUMER_DATABASE_URL": (
                "postgresql://omnis_validation_queue_consumer_login:secret"
                "@db.example.test/neondb?sslmode=require"
            ),
        })
