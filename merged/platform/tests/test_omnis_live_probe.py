from __future__ import annotations

import importlib
import sys
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

omnis_live_probe = importlib.import_module("scripts.omnis_live_probe")


class _RedirectingOpener:
    def __init__(self):
        self.calls = 0

    def open(self, request, timeout):
        self.calls += 1
        raise HTTPError(request.full_url, 302, "redirect", {}, BytesIO(b""))


def test_live_probe_does_not_forward_tenant_bearer_token_on_redirect(monkeypatch):
    opener = _RedirectingOpener()
    monkeypatch.setattr(omnis_live_probe, "_OPENER", opener)
    status, _headers, _body, _elapsed = omnis_live_probe.request(
        "GET",
        "https://omnis-api.example/v1/identity/me",
        headers={"Authorization": "Bearer short-lived-tenant-token"},
    )
    assert status == 302
    assert opener.calls == 1


def test_live_probe_opener_installs_a_no_redirect_handler():
    assert any(
        isinstance(handler, omnis_live_probe._NoRedirectHandler)
        for handler in omnis_live_probe._OPENER.handlers
    )
    handler = omnis_live_probe._NoRedirectHandler()
    request = Request("https://api.example/v1/identity/me")
    assert handler.redirect_request(
        request, None, 302, "redirect", {}, "https://other.example/"
    ) is None
