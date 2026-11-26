"""Unit tests for the free, self-hosted Ollama assistant adapter."""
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
    response = FakeResponse({"message": {"content": "Local model response"}})
    error = None
    def __init__(self, timeout):
        self.timeout = timeout
    async def __aenter__(self):
        return self
    async def __aexit__(self, *args):
        return False
    async def post(self, url, json):
        self.calls.append({"url": url, "json": json, "timeout": self.timeout})
        if self.error:
            raise self.error
        return self.response


@pytest.fixture(autouse=True)
def reset_client(monkeypatch):
    FakeClient.calls = []
    FakeClient.response = FakeResponse({"message": {"content": "Local model response"}})
    FakeClient.error = None
    monkeypatch.setattr(assistant.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(config, "OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(config, "OLLAMA_MODEL", "qwen2.5:3b")
    monkeypatch.setattr(config, "OLLAMA_TIMEOUT_SECONDS", 90)


@pytest.mark.anyio
async def test_chat_uses_configured_local_ollama_and_stored_history():
    reply = await assistant.chat(
        "Continue", [{"role": "user", "content": "Earlier question"}], max_tokens=321
    )
    assert reply == "Local model response"
    call = FakeClient.calls[0]
    assert call["url"] == "http://127.0.0.1:11434/api/chat"
    assert call["json"]["model"] == "qwen2.5:3b"
    assert call["json"]["stream"] is False
    assert call["json"]["options"]["num_predict"] == 321
    assert call["json"]["messages"][-2:] == [
        {"role": "user", "content": "Earlier question"},
        {"role": "user", "content": "Continue"},
    ]


@pytest.mark.anyio
async def test_chat_sanitizes_local_runtime_connection_failure():
    FakeClient.error = httpx.ConnectError("private host details")
    with pytest.raises(assistant.AssistantUnavailable, match="local Ollama inference is unavailable"):
        await assistant.chat("Hello")
    assert len(FakeClient.calls) == 1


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
        "provider": "ollama",
        "model": "qwen2.5:3b",
        "mode": "self_hosted",
        "billing": "no hosted inference API",
        "status": "configured",
    }
    assert "127.0.0.1" not in str(status)
