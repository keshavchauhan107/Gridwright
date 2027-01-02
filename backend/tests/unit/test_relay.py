import json
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr

from gridwright.agents.service import BUILTIN_PLANNER, ChatService
from gridwright.agents.threads import ChatMessage, Thread
from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.llm.gateway import PREFERRED_MODEL
from gridwright.services.gridwright_relay_client import relay_summary


async def test_summary_transport(test_settings: Settings) -> None:
    settings = test_settings
    settings.relay_url = None
    with pytest.raises(DependencyUnavailableError):
        await relay_summary(settings, "prompt", "text")
    settings.relay_url = "http://127.0.0.1:8098"
    settings.relay_api_key = SecretStr("example")

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer example"
        assert request.headers["x-local-only"] == "true"
        assert json.loads(request.content)["model"] == "summary"
        return httpx.Response(200, json={"choices": [{"message": {"content": " done "}}]})

    assert await relay_summary(settings, "prompt", "text", transport=httpx.MockTransport(reply)) == "done"
    with pytest.raises(DependencyUnavailableError):
        await relay_summary(settings, "p", "t", transport=httpx.MockTransport(lambda _: httpx.Response(429)))


@pytest.mark.parametrize("builtin", [True, False])
async def test_summary_fails_closed(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch, builtin: bool
) -> None:
    settings = test_settings
    settings.relay_url = "http://127.0.0.1:8098"
    relay = AsyncMock(side_effect=DependencyUnavailableError("offline"))
    monkeypatch.setattr("gridwright.agents.service.relay_summary", relay)
    service = ChatService.__new__(ChatService)
    service.services = AsyncMock(settings=settings)
    service.llm = AsyncMock()
    thread = Thread(id="test", messages=[ChatMessage(role="user", content="hello") for _ in range(17)])
    token = PREFERRED_MODEL.set(BUILTIN_PLANNER if builtin else None)
    try:
        await service._maybe_summarise(thread)
    finally:
        PREFERRED_MODEL.reset(token)
    assert "hello" in thread.summary
    assert relay.await_count == int(not builtin)
    service.llm.chat.assert_not_awaited()
