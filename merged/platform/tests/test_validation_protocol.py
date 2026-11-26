"""Unit tests for signed, execution-free OMNIS validation protocol primitives."""
from __future__ import annotations

import copy
import hashlib
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from omnis.validation_protocol import (
    MANIFEST_SCHEMA,
    RESULT_SCHEMA,
    ValidationProtocolError,
    canonical_json,
    key_id_for_public_key,
    sign_document,
    verify_manifest,
    verify_result,
)


NOW = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)


def _keys():
    scheduler = Ed25519PrivateKey.generate()
    worker = Ed25519PrivateKey.generate()

    def raw_public(key):
        return key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )

    scheduler_public = raw_public(scheduler)
    worker_public = raw_public(worker)
    return (
        scheduler,
        worker,
        {key_id_for_public_key(scheduler_public): scheduler_public},
        {key_id_for_public_key(worker_public): worker_public},
    )


def _allowed_profiles():
    return {
        "python-ci": {
            "profile_version": "1.0.0",
            "image_digest": "sha256:" + "b" * 64,
            "command_sha256": hashlib.sha256(b"fixed-command-vector").hexdigest(),
        }
    }


def _manifest_payload():
    return {
        "schema": MANIFEST_SCHEMA,
        "attempt_id": str(uuid4()),
        "tenant_id": str(uuid4()),
        "job_id": str(uuid4()),
        "proposal_sha256": hashlib.sha256(b"proposal").hexdigest(),
        "patch_sha256": hashlib.sha256(b"patch").hexdigest(),
        "repository": "example/project",
        "base_commit_sha": "a" * 40,
        "source_tree_sha256": hashlib.sha256(b"tree").hexdigest(),
        "profile_id": "python-ci",
        "profile_version": "1.0.0",
        "image_digest": "sha256:" + "b" * 64,
        "command_sha256": hashlib.sha256(b"fixed-command-vector").hexdigest(),
        "issued_at": NOW.isoformat().replace("+00:00", "Z"),
        "expires_at": (NOW + timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
        "audience": "validation-worker-pool-a",
        "nonce": "n" * 48,
    }


def _result_payload(manifest_document):
    manifest = manifest_document["payload"]
    return {
        "schema": RESULT_SCHEMA,
        "attempt_id": manifest["attempt_id"],
        "manifest_sha256": hashlib.sha256(canonical_json(manifest_document)).hexdigest(),
        "worker_id": "worker-vm-012",
        "profile_id": manifest["profile_id"],
        "image_digest": manifest["image_digest"],
        "command_sha256": manifest["command_sha256"],
        "started_at": NOW.isoformat().replace("+00:00", "Z"),
        "completed_at": (NOW + timedelta(seconds=12)).isoformat().replace("+00:00", "Z"),
        "status": "passed",
        "exit_code": 0,
        "stdout_sha256": hashlib.sha256(b"tests passed").hexdigest(),
        "stderr_sha256": hashlib.sha256(b"").hexdigest(),
        "cleanup_verified": True,
    }


def test_manifest_signature_audience_and_one_time_nonce():
    scheduler, _, scheduler_keys, _ = _keys()
    document = sign_document(
        _manifest_payload(), scheduler, purpose="omnis-validation-manifest"
    )
    consumed = set()

    def consume(nonce, expires_at):
        assert expires_at > NOW
        if nonce in consumed:
            return False
        consumed.add(nonce)
        return True

    verified = verify_manifest(
        document, scheduler_keys, expected_audience="validation-worker-pool-a",
        allowed_profiles=_allowed_profiles(), consume_nonce=consume, now=NOW,
    )
    assert verified["attempt_id"] == document["payload"]["attempt_id"]
    with pytest.raises(ValidationProtocolError, match="nonce"):
        verify_manifest(
            document, scheduler_keys, expected_audience="validation-worker-pool-a",
            allowed_profiles=_allowed_profiles(), consume_nonce=consume, now=NOW,
        )


def test_manifest_rejects_tampering_and_untrusted_scheduler_key():
    scheduler, _, scheduler_keys, _ = _keys()
    document = sign_document(
        _manifest_payload(), scheduler, purpose="omnis-validation-manifest"
    )
    changed = copy.deepcopy(document)
    changed["payload"]["repository"] = "attacker/other"
    with pytest.raises(ValidationProtocolError, match="signature"):
        verify_manifest(
            changed, scheduler_keys, expected_audience="validation-worker-pool-a",
            allowed_profiles=_allowed_profiles(), consume_nonce=lambda *_: True, now=NOW,
        )

    _, _, _, worker_keys = _keys()
    with pytest.raises(ValidationProtocolError, match="trusted keyring"):
        verify_manifest(
            document, worker_keys, expected_audience="validation-worker-pool-a",
            allowed_profiles=_allowed_profiles(), consume_nonce=lambda *_: True, now=NOW,
        )


def test_manifest_rejects_wrong_audience_expiry_and_naive_clock():
    scheduler, _, scheduler_keys, _ = _keys()
    document = sign_document(
        _manifest_payload(), scheduler, purpose="omnis-validation-manifest"
    )
    with pytest.raises(ValidationProtocolError, match="audience"):
        verify_manifest(
            document, scheduler_keys, expected_audience="different-worker",
            allowed_profiles=_allowed_profiles(), consume_nonce=lambda *_: True, now=NOW,
        )
    with pytest.raises(ValidationProtocolError, match="expired"):
        verify_manifest(
            document, scheduler_keys, expected_audience="validation-worker-pool-a",
            allowed_profiles=_allowed_profiles(), consume_nonce=lambda *_: True, now=NOW + timedelta(minutes=6),
        )
    with pytest.raises(ValidationProtocolError, match="timezone-aware"):
        verify_manifest(
            document, scheduler_keys, expected_audience="validation-worker-pool-a",
            allowed_profiles=_allowed_profiles(), consume_nonce=lambda *_: True, now=datetime(2026, 11, 26, 12, 0),
        )


def test_manifest_rejects_profile_not_in_worker_allowlist():
    scheduler, _, scheduler_keys, _ = _keys()
    payload = _manifest_payload()
    payload["profile_id"] = "arbitrary-shell"
    document = sign_document(payload, scheduler, purpose="omnis-validation-manifest")
    with pytest.raises(ValidationProtocolError, match="allowlist"):
        verify_manifest(
            document, scheduler_keys, expected_audience="validation-worker-pool-a",
            allowed_profiles=_allowed_profiles(), consume_nonce=lambda *_: True, now=NOW,
        )


def test_result_signature_binds_exact_signed_manifest():
    scheduler, worker, scheduler_keys, worker_keys = _keys()
    manifest = sign_document(
        _manifest_payload(), scheduler, purpose="omnis-validation-manifest"
    )
    result = sign_document(
        _result_payload(manifest), worker, purpose="omnis-validation-result"
    )
    verified = verify_result(
        result, worker_keys, manifest_document=manifest,
        trusted_scheduler_keys=scheduler_keys,
        trusted_worker_ids={key_id: "worker-vm-012" for key_id in worker_keys},
    expected_audience="validation-worker-pool-a",
    allowed_profiles=_allowed_profiles(),
    )
    assert verified["status"] == "passed"

    altered_manifest = copy.deepcopy(manifest)
    altered_manifest["payload"]["repository"] = "other/project"
    with pytest.raises(ValidationProtocolError, match="signature"):
        verify_result(
            result, worker_keys, manifest_document=altered_manifest,
            trusted_scheduler_keys=scheduler_keys,
            trusted_worker_ids={key_id: "worker-vm-012" for key_id in worker_keys},
        expected_audience="validation-worker-pool-a",
        allowed_profiles=_allowed_profiles(),
        )


def test_result_rejects_mismatched_manifest_digest_and_worker_key():
    scheduler, worker, scheduler_keys, worker_keys = _keys()
    manifest = sign_document(
        _manifest_payload(), scheduler, purpose="omnis-validation-manifest"
    )
    payload = _result_payload(manifest)
    payload["manifest_sha256"] = "0" * 64
    result = sign_document(payload, worker, purpose="omnis-validation-result")
    with pytest.raises(ValidationProtocolError, match="does not bind"):
        verify_result(
            result, worker_keys, manifest_document=manifest,
            trusted_scheduler_keys=scheduler_keys,
            trusted_worker_ids={key_id: "worker-vm-012" for key_id in worker_keys},
        expected_audience="validation-worker-pool-a",
        allowed_profiles=_allowed_profiles(),
        )

    valid_result = sign_document(
        _result_payload(manifest), worker, purpose="omnis-validation-result"
    )
    with pytest.raises(ValidationProtocolError, match="trusted keyring"):
        verify_result(
            valid_result, scheduler_keys, manifest_document=manifest,
            trusted_scheduler_keys=scheduler_keys,
        trusted_worker_ids={key_id: "worker-vm-012" for key_id in worker_keys},
        expected_audience="validation-worker-pool-a",
        allowed_profiles=_allowed_profiles(),
        )


def test_result_worker_id_must_match_trusted_key_identity():
    scheduler, worker, scheduler_keys, worker_keys = _keys()
    manifest = sign_document(
        _manifest_payload(), scheduler, purpose="omnis-validation-manifest"
    )
    payload = _result_payload(manifest)
    payload["worker_id"] = "unregistered-worker"
    result = sign_document(payload, worker, purpose="omnis-validation-result")
    with pytest.raises(ValidationProtocolError, match="worker identity"):
        verify_result(
            result, worker_keys, manifest_document=manifest,
            trusted_scheduler_keys=scheduler_keys,
            trusted_worker_ids={key_id: "worker-vm-012" for key_id in worker_keys},
        expected_audience="validation-worker-pool-a",
        allowed_profiles=_allowed_profiles(),
        )


def test_passing_result_requires_success_exit_and_verified_cleanup():
    scheduler, worker, scheduler_keys, worker_keys = _keys()
    manifest = sign_document(
        _manifest_payload(), scheduler, purpose="omnis-validation-manifest"
    )
    payload = _result_payload(manifest)
    payload["cleanup_verified"] = False
    result = sign_document(payload, worker, purpose="omnis-validation-result")
    with pytest.raises(ValidationProtocolError, match="passing result"):
        verify_result(
            result, worker_keys, manifest_document=manifest,
            trusted_scheduler_keys=scheduler_keys,
        trusted_worker_ids={key_id: "worker-vm-012" for key_id in worker_keys},
        expected_audience="validation-worker-pool-a",
        allowed_profiles=_allowed_profiles(),
        )


def test_canonical_json_rejects_non_json_object_keys_and_nan():
    with pytest.raises(ValidationProtocolError, match="keys must be strings"):
        canonical_json({1: "ambiguous", "1": "collision"})
    with pytest.raises(ValidationProtocolError, match="non-finite"):
        canonical_json({"measurement": float("nan")})


def test_result_must_complete_within_signed_manifest_lifetime():
    scheduler, worker, scheduler_keys, worker_keys = _keys()
    manifest = sign_document(
        _manifest_payload(), scheduler, purpose="omnis-validation-manifest"
    )
    payload = _result_payload(manifest)
    payload["completed_at"] = (NOW + timedelta(minutes=6)).isoformat().replace("+00:00", "Z")
    result = sign_document(payload, worker, purpose="omnis-validation-result")
    with pytest.raises(ValidationProtocolError, match="timestamps"):
        verify_result(
            result, worker_keys, manifest_document=manifest,
            trusted_scheduler_keys=scheduler_keys,
            trusted_worker_ids={key_id: "worker-vm-012" for key_id in worker_keys},
        expected_audience="validation-worker-pool-a",
        allowed_profiles=_allowed_profiles(),
        )


def test_manifest_requires_pinned_image_and_immutable_commit():
    scheduler, _, scheduler_keys, _ = _keys()
    payload = _manifest_payload()
    payload["image_digest"] = "latest"
    document = sign_document(payload, scheduler, purpose="omnis-validation-manifest")
    with pytest.raises(ValidationProtocolError, match="pinned"):
        verify_manifest(
            document, scheduler_keys, expected_audience="validation-worker-pool-a",
            allowed_profiles=_allowed_profiles(), consume_nonce=lambda *_: True, now=NOW,
        )
