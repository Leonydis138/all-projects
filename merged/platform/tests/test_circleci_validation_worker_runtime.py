from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from omnis.circleci_validation_worker_runtime import (
    CircleCICredentialExchangeClient,
    CircleCIValidationAttemptWorker,
    CircleCIValidationWorkerConfigurationError,
    CircleCIValidationWorkerError,
    build_circleci_validation_worker_from_env,
)
from omnis.validation_protocol import canonical_json, sha256_hex


WORKER = "omnis-circleci-worker-01"


def _claim(attempt_id: str, tenant_id: str, job_id: str, snapshot: str, patch: str):
    manifest = {
        "payload": {
            "attempt_id": attempt_id,
            "tenant_id": tenant_id,
            "job_id": job_id,
            "audience": WORKER,
            "source_tree_sha256": snapshot,
            "patch_sha256": patch,
            "profile_id": "python-ci",
        },
        "signature": "signed-by-scheduler",
    }
    return {
        "tenant_id": tenant_id,
        "job_id": job_id,
        "attempt_id": attempt_id,
        "worker_id": WORKER,
        "manifest_sha256": sha256_hex(canonical_json(manifest)),
        "signed_manifest": manifest,
    }


class _ArtifactStore:
    def __init__(self, snapshot: str, patch: str):
        self.snapshot = snapshot
        self.patch = patch
        self.deleted = False
        self.get_called = False

    def get(self, attempt_id, *, expected_source_tree_sha256, expected_patch_sha256):
        self.get_called = True
        assert expected_source_tree_sha256 == self.snapshot
        assert expected_patch_sha256 == self.patch
        return SimpleNamespace(
            snapshot_path=Path("/tmp/omnis-test-snapshot"),
            patch="verified patch",
            source_tree_sha256=self.snapshot,
            patch_sha256=self.patch,
        )

    def delete(self, attempt_id):
        self.deleted = True


class _SignedWorker:
    def __init__(self, attempt_id: str):
        self.attempt_id = attempt_id

    def execute(self, **kwargs):
        assert kwargs["manifest_document"]["payload"]["attempt_id"] == self.attempt_id
        assert kwargs["patch"] == "verified patch"
        return {
            "payload": {
                "attempt_id": self.attempt_id,
                "manifest_sha256": sha256_hex(canonical_json({
                    "payload": {
                        "attempt_id": self.attempt_id,
                        "tenant_id": kwargs["manifest_document"]["payload"]["tenant_id"],
                        "job_id": kwargs["manifest_document"]["payload"]["job_id"],
                        "audience": WORKER,
                        "source_tree_sha256": kwargs["manifest_document"]["payload"]["source_tree_sha256"],
                        "patch_sha256": kwargs["manifest_document"]["payload"]["patch_sha256"],
                        "profile_id": "python-ci",
                    },
                    "signature": "signed-by-scheduler",
                })),
                "worker_id": WORKER,
                "cleanup_verified": True,
                "status": "passed",
            },
            "signature": {"key_id": "test", "signature": "test-signature"},
        }


def _worker(attempt_id, snapshot, patch, *, claim=None):
    tenant_id, job_id = str(uuid4()), str(uuid4())
    claim = claim or _claim(attempt_id, tenant_id, job_id, snapshot, patch)
    store = _ArtifactStore(snapshot, patch)
    receipts = []

    def result_transport(envelope, token):
        assert token == "result-token"
        assert envelope["manifest_document"] == claim["signed_manifest"]
        receipt = {
            "validation_id": str(uuid4()),
            "tenant_id": tenant_id,
            "job_id": job_id,
            "attempt_id": attempt_id,
            "status": "passed",
            "idempotent_replay": False,
        }
        receipts.append(receipt)
        return receipt

    worker = CircleCIValidationAttemptWorker(
        worker_id=WORKER,
        exchange=lambda **kwargs: "claim-token",
        claim_transport=lambda message, token: claim,
        result_transport=result_transport,
        artifact_store=store,
        signed_worker=_SignedWorker(attempt_id),
        policy_resolver=lambda profile: {"profile_id": profile},
        result_credential=lambda attempt: "result-token",
        manifest_verifier=lambda document: document["payload"],
    )
    return worker, store, receipts


def test_circleci_credential_exchange_uses_oidc_v3_and_transport_secret():
    response_body = json.dumps({
        "credential": "short-lived-claim-token",
        "token_type": "Bearer",
        "expires_in": 120,
    }).encode()

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, limit):
            assert limit > len(response_body)
            return response_body

    class Opener:
        def open(self, request, timeout):
            self.request = request
            self.timeout = timeout
            return Response()

    client = CircleCICredentialExchangeClient(
        url="https://exchange.example.com/v1/internal/validation/circleci/credential",
        transport_secret="x" * 48,
    )
    opener = Opener()
    client.opener = opener
    attempt = str(uuid4())
    assert client.exchange(attempt_id=attempt, oidc_token="circleci-v3-jwt") == "short-lived-claim-token"
    headers = {key.lower(): value for key, value in opener.request.header_items()}
    assert headers["authorization"] == "Bearer circleci-v3-jwt"
    assert headers["x-omnis-circleci-exchange-key"] == "x" * 48
    assert json.loads(opener.request.data) == {"attempt_id": attempt}
    assert opener.timeout == 15


def test_circleci_exchange_rejects_non_https_and_wrong_route():
    with pytest.raises(CircleCIValidationWorkerConfigurationError):
        CircleCICredentialExchangeClient(
            url="http://exchange.example.com/v1/internal/validation/circleci/credential",
            transport_secret="x" * 48,
        )
    with pytest.raises(CircleCIValidationWorkerConfigurationError):
        CircleCICredentialExchangeClient(
            url="https://exchange.example.com/unexpected",
            transport_secret="x" * 48,
        )


def test_circleci_worker_claims_one_attempt_downloads_verifies_and_submits_result():
    attempt, snapshot, patch = str(uuid4()), "a" * 64, "b" * 64
    worker, store, receipts = _worker(attempt, snapshot, patch)
    receipt = worker.run_attempt(
        attempt_id=attempt,
        expected_snapshot_sha256=snapshot,
        expected_patch_sha256=patch,
        oidc_token="circleci-v3-jwt",
    )
    assert receipt == receipts[0]
    assert receipt["status"] == "passed"
    assert store.get_called is True
    assert store.deleted is True


def test_circleci_worker_rejects_pipeline_digest_mismatch_before_artifact_download():
    attempt, snapshot, patch = str(uuid4()), "a" * 64, "b" * 64
    worker, store, receipts = _worker(attempt, snapshot, patch)
    with pytest.raises(CircleCIValidationWorkerError, match="pipeline attempt parameters"):
        worker.run_attempt(
            attempt_id=attempt,
            expected_snapshot_sha256="c" * 64,
            expected_patch_sha256=patch,
            oidc_token="circleci-v3-jwt",
        )
    assert store.get_called is False
    assert receipts == []


def test_circleci_worker_rejects_manifest_digest_tampering():
    attempt, snapshot, patch = str(uuid4()), "a" * 64, "b" * 64
    tenant_id, job_id = str(uuid4()), str(uuid4())
    claim = _claim(attempt, tenant_id, job_id, snapshot, patch)
    claim["signed_manifest"]["payload"]["job_id"] = str(uuid4())
    worker, store, receipts = _worker(attempt, snapshot, patch, claim=claim)
    with pytest.raises(CircleCIValidationWorkerError):
        worker.run_attempt(
            attempt_id=attempt,
            expected_snapshot_sha256=snapshot,
            expected_patch_sha256=patch,
            oidc_token="circleci-v3-jwt",
        )
    assert store.get_called is False
    assert receipts == []


def test_circleci_worker_runtime_is_disabled_by_default_and_fails_closed():
    assert build_circleci_validation_worker_from_env({}) is None
    with pytest.raises(CircleCIValidationWorkerConfigurationError, match="missing"):
        build_circleci_validation_worker_from_env({
            "OMNIS_CIRCLECI_WORKER_ENABLED": "true",
        })


def test_circleci_worker_requires_exact_job_name_and_v3_token():
    env = {
        "OMNIS_CIRCLECI_WORKER_ENABLED": "true",
        "OMNIS_CIRCLECI_WORKER_CREDENTIAL_EXCHANGE_URL": (
            "https://exchange.example.com/v1/internal/validation/circleci/credential"
        ),
        "OMNIS_CIRCLECI_WORKER_EXCHANGE_TRANSPORT_SECRET": "x" * 48,
        "OMNIS_CIRCLECI_WORKER_CLAIM_URL": "https://claim.example.com/v1/internal/validation/circleci/dispatch/claim",
        "OMNIS_CIRCLECI_WORKER_RESULT_URL": "https://result.example.com/v1/internal/validation/results",
        "OMNIS_CIRCLECI_WORKER_ARTIFACT_BASE_URL": "https://artifact.example.com/v1",
        "OMNIS_CIRCLECI_WORKER_ARTIFACT_ROOT": "/tmp/omnis-circleci-worker",
        "OMNIS_CIRCLECI_WORKER_ID": WORKER,
        "OMNIS_CIRCLECI_WORKER_JOB_NAME": "omnis-validation-attempt",
        "OMNIS_CIRCLECI_WORKER_RESULT_CREDENTIAL_PRIVATE_KEY_B64": "x",
        "OMNIS_CIRCLECI_WORKER_ARTIFACT_CREDENTIAL_PRIVATE_KEY_B64": "y",
        "OMNIS_CIRCLECI_WORKER_RESULT_SIGNING_PRIVATE_KEY_B64": "z",
        "OMNIS_CIRCLECI_WORKER_SCHEDULER_PUBLIC_KEYS_JSON": "{}",
        "OMNIS_CIRCLECI_WORKER_RESULT_WORKER_IDS_JSON": "{}",
        "OMNIS_CIRCLECI_WORKER_PROFILES_JSON": "{}",
        "CIRCLE_OIDC_TOKEN_V3": "token",
        "CIRCLE_JOB": "different-job",
    }
    with pytest.raises(CircleCIValidationWorkerConfigurationError, match="CIRCLE_JOB"):
        build_circleci_validation_worker_from_env(env)

    env["CIRCLE_JOB"] = "omnis-validation-attempt"
    env.pop("CIRCLE_OIDC_TOKEN_V3")
    with pytest.raises(CircleCIValidationWorkerConfigurationError, match="CIRCLE_OIDC_TOKEN_V3"):
        build_circleci_validation_worker_from_env(env)


def test_circleci_worker_verifies_manifest_before_fetching_artifacts():
    attempt, snapshot, patch = str(uuid4()), "a" * 64, "b" * 64
    worker, store, receipts = _worker(attempt, snapshot, patch)
    worker.manifest_verifier = lambda document: (_ for _ in ()).throw(ValueError("bad signature"))
    with pytest.raises(CircleCIValidationWorkerError, match="signature or policy"):
        worker.run_attempt(
            attempt_id=attempt,
            expected_snapshot_sha256=snapshot,
            expected_patch_sha256=patch,
            oidc_token="circleci-v3-jwt",
        )
    assert store.get_called is False
    assert receipts == []
