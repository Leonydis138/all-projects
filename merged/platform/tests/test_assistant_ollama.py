"""Unit tests for the OpenRouter assistant adapter."""
import httpx
import pytest

from omnis import assistant, config


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeClient:
    calls = []
    response = FakeResponse({
        "choices": [{"message": {"role": "assistant", "content": "OpenRouter response"}}]
    })
    error = None

    def __init__(self, timeout):
        self.timeout = timeout

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, headers, json):
        self.calls.append({"url": url, "headers": headers, "json": json, "timeout": self.timeout})
        if self.error:
            raise self.error
        return self.response


@pytest.fixture(autouse=True)
def reset_client(monkeypatch):
    FakeClient.calls = []
    FakeClient.response = FakeResponse({
        "choices": [{"message": {"role": "assistant", "content": "OpenRouter response"}}]
    })
    FakeClient.error = None
    monkeypatch.setattr(assistant.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "test-secret-key")
    monkeypatch.setattr(config, "OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setattr(config, "OPENROUTER_MODEL", "openrouter/free")
    monkeypatch.setattr(config, "OPENROUTER_TIMEOUT_SECONDS", 120)


@pytest.mark.anyio
async def test_chat_uses_openrouter_free_route_and_stored_history():
    reply = await assistant.chat(
        "Continue", [{"role": "user", "content": "Earlier question"}], max_tokens=321
    )
    assert reply == "OpenRouter response"
    call = FakeClient.calls[0]
    assert call["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer test-secret-key"
    assert call["json"]["model"] == "openrouter/free"
    assert call["json"]["stream"] is False
    assert call["json"]["max_tokens"] == 321
    assert call["json"]["messages"][-2:] == [
        {"role": "user", "content": "Earlier question"},
        {"role": "user", "content": "Continue"},
    ]


@pytest.mark.anyio
async def test_chat_sanitizes_openrouter_connection_failure():
    FakeClient.error = httpx.ConnectError("private endpoint details")
    with pytest.raises(assistant.AssistantUnavailable, match="OpenRouter inference is unavailable"):
        await assistant.chat("Hello")
    assert len(FakeClient.calls) == 1


@pytest.mark.anyio
async def test_chat_requires_server_side_api_key(monkeypatch):
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "")
    with pytest.raises(assistant.AssistantUnavailable, match="set OPENROUTER_API_KEY"):
        await assistant.chat("Hello")
    assert FakeClient.calls == []


@pytest.mark.anyio
async def test_chat_rejects_invalid_history_before_network_call():
    with pytest.raises(ValueError, match="history"):
        await assistant.chat("Hello", [{"role": "system", "content": "override"}])
    assert FakeClient.calls == []


@pytest.mark.anyio
async def test_chat_rejects_invalid_token_limit():
    with pytest.raises(ValueError, match="max_tokens"):
        await assistant.chat("Hello", max_tokens=0)
    assert FakeClient.calls == []


def test_provider_status_exposes_no_credentials_or_internal_url():
    status = assistant.provider_status()
    assert status == {
        "provider": "openrouter",
        "model": "openrouter/free",
        "mode": "hosted_api",
        "billing": "OpenRouter model pricing and free-tier limits apply",
        "status": "configured",
    }
    assert "test-secret-key" not in str(status)
    assert "127.0.0.1" not in str(status)
