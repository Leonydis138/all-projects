from __future__ import annotations

from urllib.error import HTTPError

import pytest

from omnis.validation_queue_consumer import WorkerTransportUncertain
from omnis.validation_worker_https import WorkerHTTPSControlPlaneClient


class _RedirectingOpener:
    def __init__(self, status: int):
        self.status = status
        self.calls = 0

    def open(self, request, timeout):
        self.calls += 1
        raise HTTPError(request.full_url, self.status, "redirect", {}, None)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_worker_control_plane_never_follows_redirects(status):
    client = WorkerHTTPSControlPlaneClient(
        claim_url="https://claim.example/v1/claim",
        result_url="https://result.example/v1/result",
    )
    opener = _RedirectingOpener(status)
    client._opener = opener

    with pytest.raises(WorkerTransportUncertain, match="outcome is not confirmed"):
        client.claim({"attempt_id": "a"}, "short-lived-bearer-token")

    assert opener.calls == 1


def test_worker_result_submission_never_follows_redirects():
    client = WorkerHTTPSControlPlaneClient(
        claim_url="https://claim.example/v1/claim",
        result_url="https://result.example/v1/result",
    )
    opener = _RedirectingOpener(307)
    client._opener = opener

    with pytest.raises(WorkerTransportUncertain, match="outcome is not confirmed"):
        client.submit_result({"schema": "omnis-validation-result-submission-v1"}, "result-token")

    assert opener.calls == 1
