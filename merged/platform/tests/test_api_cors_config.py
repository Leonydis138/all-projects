import pytest

from omnis.api import _configured_cors_origins


def test_cors_origins_are_exact_canonicalized_and_deduplicated():
    assert _configured_cors_origins(
        " HTTPS://CHAT.EXAMPLE.COM:443/ ,https://admin.example.com,https://chat.example.com "
    ) == ["https://chat.example.com", "https://admin.example.com"]


def test_empty_cors_configuration_disables_cross_origin_browser_access():
    assert _configured_cors_origins(None) == []
    assert _configured_cors_origins("") == []


def test_cors_accepts_ipv6_and_non_default_ports():
    assert _configured_cors_origins("http://[::1]:8080,https://chat.example.com:8443") == [
        "http://[::1]:8080",
        "https://chat.example.com:8443",
    ]


@pytest.mark.parametrize(
    "value",
    [
        "*",
        "https://chat.example.com/path",
        "https://chat.example.com///",
        "https://user:password@chat.example.com",
        "javascript://chat.example.com",
        "https://chat.example.com?debug=1",
        "https://chat.example.com:99999",
        "https://chat.example.com:",
        "https://chat example.com",
        "https:///missing-host",
    ],
)
def test_cors_rejects_wildcards_and_non_origin_values(value):
    with pytest.raises(ValueError):
        _configured_cors_origins(value)


def test_cors_middleware_allows_configured_preflight_headers():
    from fastapi import FastAPI
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_configured_cors_origins("https://chat.example.com"),
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-OMNIS-Tenant"],
        max_age=600,
    )

    @app.post("/v1/identity/me")
    def identity():
        return {"ok": True}

    response = TestClient(app).options(
        "/v1/identity/me",
        headers={
            "Origin": "https://chat.example.com",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type,x-omnis-tenant",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://chat.example.com"
    assert "POST" in response.headers["access-control-allow-methods"]
    assert response.headers["access-control-allow-credentials"] == "false"


def test_cors_middleware_does_not_reflect_unconfigured_origins():
    from fastapi import FastAPI
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_configured_cors_origins("https://chat.example.com"),
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-OMNIS-Tenant"],
    )
    response = TestClient(app).get(
        "/health", headers={"Origin": "https://attacker.example"}
    )
    assert "access-control-allow-origin" not in response.headers
