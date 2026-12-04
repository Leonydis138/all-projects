from __future__ import annotations

import hashlib
import json
from contextlib import closing
from urllib.error import HTTPError

import pytest

from omnis.validation_scheduler_artifact_upload import (
    SchedulerArtifactTransportConfigurationError,
    SchedulerArtifactTransportUncertain,
    SchedulerArtifactUploadClient,
)


class FakeResponse:
    status = 201

    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, limit=-1):
        return self.body[:limit]


class FakeOpener:
    def __init__(self, *, corrupt_receipt: bool = False):
        self.requests = []
        self.corrupt_receipt = corrupt_receipt

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        name = request.full_url.rsplit("/", 1)[-1]
        body = request.data
        receipt = {
            "attempt_id": request.full_url.split("/v1/attempts/", 1)[1].split("/", 1)[0],
            "artifact_name": name,
            "sha256": hashlib.sha256(body).hexdigest(),
            "size_bytes": len(body),
        }
        if self.corrupt_receipt:
            receipt["sha256"] = "0" * 64
        return FakeResponse(json.dumps(receipt).encode("utf-8"))


def test_upload_sends_only_snapshot_and_patch_and_validates_receipts():
    opener = FakeOpener()
    client = SchedulerArtifactUploadClient(
        base_url="https://artifacts.example",
        opener=opener,
    )
    attempt = "c0a80101-0000-4000-8000-000000000001"
    receipts = client.upload(
        attempt_id=attempt,
        worker_id="worker-a",
        credential="opaque.scheduler.token",
        snapshot=b"snapshot bytes",
        patch=b"diff bytes",
    )

    assert set(receipts) == {"snapshot.tar", "patch.diff"}
    assert len(opener.requests) == 2
    for request, timeout in opener.requests:
        assert request.get_method() == "PUT"
        assert request.full_url.startswith(
            f"https://artifacts.example/v1/attempts/{attempt}/artifacts/"
        )
        assert request.get_header("Authorization") == "Bearer opaque.scheduler.token"
        assert request.get_header("Content-type") == "application/octet-stream"
        assert request.get_header("X-omnis-artifact-sha256") == hashlib.sha256(request.data).hexdigest()
        assert timeout == 20


def test_upload_rejects_a_receipt_for_different_content():
    client = SchedulerArtifactUploadClient(
        base_url="https://artifacts.example",
        opener=FakeOpener(corrupt_receipt=True),
    )
    with pytest.raises(SchedulerArtifactTransportUncertain, match="receipt"):
        client.upload(
            attempt_id="c0a80101-0000-4000-8000-000000000001",
            worker_id="worker-a",
            credential="opaque.scheduler.token",
            snapshot=b"snapshot bytes",
            patch=b"diff bytes",
        )


@pytest.mark.parametrize(
    "url",
    [
        "http://artifacts.example",
        "https://user:password@artifacts.example",
        "https://artifacts.example/path?redirect=1",
        "https://artifacts.example/#fragment",
    ],
)
def test_configuration_rejects_unsafe_endpoint(url):
    with pytest.raises(SchedulerArtifactTransportConfigurationError):
        SchedulerArtifactUploadClient(base_url=url)


def test_upload_rejects_noncanonical_attempt_before_network_io():
    opener = FakeOpener()
    client = SchedulerArtifactUploadClient(
        base_url="https://artifacts.example",
        opener=opener,
    )
    with pytest.raises(SchedulerArtifactTransportUncertain, match="canonical UUID"):
        client.upload(
            attempt_id="not-a-uuid",
            worker_id="worker-a",
            credential="opaque.scheduler.token",
            snapshot=b"snapshot bytes",
            patch=b"diff bytes",
        )
    assert opener.requests == []


def test_upload_rejects_empty_artifact():
    client = SchedulerArtifactUploadClient(
        base_url="https://artifacts.example",
        opener=FakeOpener(),
    )
    with pytest.raises(SchedulerArtifactTransportUncertain, match="empty"):
        client.upload(
            attempt_id="c0a80101-0000-4000-8000-000000000001",
            worker_id="worker-a",
            credential="opaque.scheduler.token",
            snapshot=b"",
            patch=b"diff bytes",
        )
