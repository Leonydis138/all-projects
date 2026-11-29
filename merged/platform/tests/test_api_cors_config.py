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
