"""The voice API: /voice/route, /voice/status, /voice/commands, the chat context, and the stream proxy to Gridwright Voice."""

from __future__ import annotations

import asyncio
import json
import socket
import time
from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.server import ServerConnection, serve

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.main import create_app
from gridwright.services.container import Services
from gridwright.services.gridwright_voice_client import (
    GridVoiceClient,
    GridVoiceStreamError,
    health_http_client,
)
from gridwright.store.memory import MemoryStore
from gridwright.voice import stream as stream_module
from gridwright.voice.catalogue import builtin_catalogue
from gridwright.voice.runtime import LOADING_TTL_S, STATUS_TTL_S, VoiceRuntime, voice_runtime

SCREEN = {"view": "geo", "active_feeder": "RVSD-11KV-000001", "active_feeder_name": "FEEDER ONE"}
READY = {"type": "ready", "session_id": "s1", "model": "small", "device": "cpu", "language": "en",
         "sample_rate": 16000}  # fmt: skip
FINAL = {"type": "final", "utterance_id": "u1", "text": "", "language": "en", "audio_ms": 1200, "latency_ms": 310,
         "avg_logprob": -0.2, "no_speech_prob": 0.01}  # fmt: skip


def _settings(client: TestClient) -> Settings:
    return cast(Any, client.app).state.settings


def _services(client: TestClient) -> Services:
    return cast(Any, client.app).state.services


@pytest.fixture
def client(test_settings: Settings, seeded_store: MemoryStore) -> Iterator[TestClient]:
    test_settings.voice_url = None  # backend/.env may point at a running service
    test_settings.voice_api_key = None
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        yield c


# ------------------------------------------------------------------------------------------------ HTTP
def test_route(client: TestClient) -> None:
    r = client.post("/api/v1/voice/route", json={"text": "open feeder alpha", "context": SCREEN})
    assert r.status_code == 200
    body = r.json()
    assert body["kind"] == "ui" and body["command_id"] == "feeder.open" and body["tier"] == 1
    assert body["actions"] == [{"type": "focus_feeder", "feeder": "HLTP-11KV-000002"}]  # from the hierarchy
    run = client.post("/api/v1/voice/route", json={"text": "Run a load flow.", "context": SCREEN}).json()
    assert run["kind"] == "chat" and run["chat_text"] == "Run a load flow on feeder RVSD-11KV-000001"
    assert run["model"] == "builtin::planner"
    noise = client.post("/api/v1/voice/route", json={"text": "uh", "context": {"unknown": 1}}).json()
    assert noise["kind"] == "none"
    other = client.post("/api/v1/voice/route", json={"text": "How many feeders are there?"}).json()
    assert (
        other["kind"] == "chat" and other["tier"] == 3 and other["chat_text"] == "How many feeders are there?"
    )
    assert client.post("/api/v1/voice/route", json={"text": "x" * 2001}).status_code == 422


def test_route_with_confidence(client: TestClient) -> None:
    """F1: Gridwright Voice's confidence fields are optional; an unreliable "Yes." asks instead of confirming."""
    unsure = {"text": "Yes.", "context": SCREEN, "no_speech_prob": 0.9, "avg_logprob": -0.4}
    body = client.post("/api/v1/voice/route", json=unsure).json()
    assert (body["kind"], body["low_confidence"], body["say"]) == ("none", True, 'Did you say "Yes"?')
    assert body["control"] == "confirm" and body["command_id"] == "control.confirm"
    sure = client.post("/api/v1/voice/route", json={**unsure, "no_speech_prob": 0.05}).json()
    assert sure["kind"] == "control" and sure["low_confidence"] is False
    browser = client.post("/api/v1/voice/route", json={"text": "Yes.", "context": SCREEN}).json()
    assert browser["kind"] == "control"  # no confidence from the browser's speech API: no gate
    schematic = {**SCREEN, "view": "schematic"}  # a percentage is a Schematic zoom (C2)
    ui = client.post(
        "/api/v1/voice/route", json={**unsure, "text": "Zoom to 150 percent.", "context": schematic}
    ).json()
    assert ui["kind"] == "ui" and ui["actions"] == [{"type": "zoom", "zoom": 150}]
    assert ui["say"] == "Zoom to 150 percent"


def test_status_without_grid_voice(client: TestClient) -> None:
    assert client.get("/api/v1/voice/status").json() == {
        "engine": "browser", "configured": False, "reachable": False, "model": None, "language": "en",
        "error": None, "camera": True, "replies": True,
    }  # fmt: skip


def test_status_with_grid_voice(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def healthy(self: GridVoiceClient, wait_s: float = 1.5) -> dict[str, Any]:
        calls.append(self.base)
        return {"status": "ok", "model": "small", "device": "cpu"}

    monkeypatch.setattr(GridVoiceClient, "health", healthy)
    _settings(client).voice_url = "http://voice.test:8096/"
    status = client.get("/api/v1/voice/status").json()
    assert status == {
        "engine": "gridwright-voice",
        "configured": True,
        "reachable": True,
        "model": "small",
        "language": "en",
        "error": None,
        "camera": True,
        "replies": True,
    }
    client.get("/api/v1/voice/status")
    assert calls == ["http://voice.test:8096"]  # cached for a few seconds


@pytest.mark.parametrize(
    ("health", "error", "ttl"),
    [
        (
            {"status": "ok", "model": "base", "loaded": False, "auth": "not_required"},
            "loading",
            LOADING_TTL_S,
        ),
        ({"status": "ok", "model": "base", "loaded": True, "auth": "invalid"}, "unauthorised", STATUS_TTL_S),
        ({"status": "ok", "model": "base", "loaded": False, "auth": "invalid"}, "unauthorised", STATUS_TTL_S),
        ({"status": "degraded", "model": "base", "loaded": False, "auth": "ok"}, "degraded", STATUS_TTL_S),
    ],
)
def test_status_explains_a_reachable_service_that_is_not_used(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, health: dict[str, Any], error: str, ttl: float
) -> None:
    """F2: model still loading (cached 2 s, not 10), the app's key rejected, or the service degraded."""

    async def answer(self: GridVoiceClient, wait_s: float = 1.5) -> dict[str, Any]:
        return health

    monkeypatch.setattr(GridVoiceClient, "health", answer)
    _settings(client).voice_url = "http://voice.test:8096"
    before = time.monotonic()
    status = client.get("/api/v1/voice/status").json()
    assert status == {"engine": "browser", "configured": True, "reachable": True, "model": "base",
                      "language": "en", "error": error, "camera": True, "replies": True}  # fmt: skip
    cached = voice_runtime(_services(client))._status
    assert cached is not None and before + ttl - 0.5 <= cached[0] <= time.monotonic() + ttl


def test_status_when_grid_voice_is_down(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def down(self: GridVoiceClient, wait_s: float = 1.5) -> dict[str, Any]:
        raise DependencyUnavailableError("not reachable")

    monkeypatch.setattr(GridVoiceClient, "health", down)
    _settings(client).voice_url = "http://voice.test:8096"
    status = client.get("/api/v1/voice/status").json()
    assert status["engine"] == "browser" and status["configured"] is True and status["reachable"] is False
    assert status["error"] is None


async def test_health_sends_the_key_on_the_shared_client(test_settings: Settings) -> None:
    """F2/F3: /health gets X-API-Key; the call is capped as a whole."""
    seen: list[str | None] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("X-API-Key"))
        if request.url.host == "slow.test":
            await asyncio.sleep(5)
        return httpx.Response(200, json={"status": "ok", "loaded": True, "auth": "ok"})

    test_settings.voice_url = "http://voice.test:8096"
    test_settings.voice_api_key = SecretStr("voice-key")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        assert (await GridVoiceClient(test_settings, http).health())["auth"] == "ok"
        test_settings.voice_url = "http://slow.test:8096"
        started = time.perf_counter()
        with pytest.raises(DependencyUnavailableError, match="not reachable"):
            await GridVoiceClient(test_settings, http).health(wait_s=0.2)
        assert time.perf_counter() - started < 1.0
    assert seen == ["voice-key", "voice-key"]


async def test_runtime_keeps_one_http_client(services: Services) -> None:
    """F3: one lazily created client per runtime, proxies ignored, closed on shutdown (a closer)."""
    services.settings.voice_url = "http://127.0.0.1:8096"
    runtime = voice_runtime(services)
    assert runtime.aclose in services.extras["closers"]
    first = runtime.http_client()
    assert runtime.http_client() is first and first.trust_env is False
    assert health_http_client("https://voice.example").trust_env is False
    await runtime.aclose()
    assert first.is_closed
    second = runtime.http_client()  # a new one after a close
    assert second is not first and not second.is_closed
    await runtime.aclose()


async def test_status_after_upstream_refusals(services: Services) -> None:
    """F2: after unauthorised / busy the status says browser for the TTL; other failures forget it."""
    services.settings.voice_url = "http://voice.test:8096"
    runtime = VoiceRuntime(services)
    runtime.remember_stream_error("busy")
    assert await runtime.status() == {"engine": "browser", "configured": True, "reachable": True, "model": None,
                                      "language": "en", "error": "busy", "camera": True,
                                      "replies": True}  # fmt: skip
    assert runtime._status is not None and runtime._status[0] > time.monotonic() + STATUS_TTL_S - 1
    runtime.remember_stream_error("engine_unavailable")
    assert runtime._status is None


def test_commands(client: TestClient) -> None:
    body = client.get("/api/v1/voice/commands").json()
    assert body["version"] == builtin_catalogue().version
    ids = [c["id"] for c in body["commands"]]
    assert ids == [c.id for c in builtin_catalogue().commands]
    first = body["commands"][0]
    assert set(first) == {"id", "kind", "examples", "say"} and first["examples"]


def test_chat_message_takes_the_screen_context(client: TestClient) -> None:
    context = {
        **SCREEN,
        "selection": [{"type": "breaker", "id": "BRK-1"}],
        "panels": {"chat": True, "findings": 2, "future_panel": True},
        "map": {"center": [77.2, 28.7], "zoom": 13, "bbox": [77.1, 28.6, 77.3, 28.8]},
        "overlay": {"study_id": "st_1", "name": "voltage"},
        "something_new": {"a": 1},
    }
    r = client.post(
        "/api/v1/chat/threads/new/messages",
        params={"stream": False},
        json={"content": "validate it", "context": context},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert "RVSD-11KV-000001" in body["message"]["content"]
    thread = client.get(f"/api/v1/chat/threads/{body['thread_id']}").json()
    assert thread["messages"][0]["content"] == "validate it"
    too_long = {"content": "hi", "context": {"active_feeder": "X" * 65}}
    assert (
        client.post("/api/v1/chat/threads/new/messages", params={"stream": False}, json=too_long).status_code
        == 422
    )


# ------------------------------------------------------------------------------------------------ stream proxy
class FakeUpstream:
    """Gridwright Voice's stream: says ready, and on stop sends a partial and a final, then closes.

    ``flush_s``: the final comes that long after ``stop``; ``close=False``: it never closes; ``refuse``: an error
    event with that code instead of ``ready``, then a broken connection; ``final``: fields of the final.
    """

    def __init__(
        self,
        start: dict[str, Any],
        final_text: str = "run a load flow",
        fail: bool = False,
        flush_s: float = 0.0,
        close: bool = True,
        refuse: str | None = None,
        final: dict[str, Any] | None = None,
    ) -> None:
        self.start = start
        self.messages: list[dict[str, Any]] = []
        self.audio = bytearray()
        self.closed = False
        self.final_text = final_text
        self.fail = fail
        self.flush_s = flush_s
        self.close_after_stop = close
        self.final = final or {}
        self.queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        if refuse:
            self.queue.put_nowait({"type": "error", "code": refuse, "message": f"Refused: {refuse}"})
            self.queue.put_nowait({"type": "broken"})
        else:
            self.queue.put_nowait(dict(READY))

    async def send_json(self, message: dict[str, Any]) -> None:
        self.messages.append(message)
        if message["type"] == "stop":
            await self.queue.put({"type": "partial", "utterance_id": "u1", "text": "run a"})
            if self.fail:
                await self.queue.put({"type": "broken"})
                return
            asyncio.get_running_loop().create_task(self._flush())

    async def _flush(self) -> None:
        await asyncio.sleep(self.flush_s)  # the engine still transcribing the last utterance
        await self.queue.put({**FINAL, "text": self.final_text, **self.final})
        if self.close_after_stop:
            await self.queue.put(None)

    async def send_audio(self, data: bytes) -> None:
        self.audio += data

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        while (event := await self.queue.get()) is not None:
            if event["type"] == "broken":
                raise DependencyUnavailableError("The Gridwright Voice stream broke off (close code 1008)")
            yield event

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def upstream_options() -> dict[str, Any]:
    return {}


@pytest.fixture
def upstreams(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, upstream_options: dict[str, Any]
) -> list[FakeUpstream]:
    opened: list[FakeUpstream] = []

    async def open_stream(self: GridVoiceClient, start: dict[str, Any]) -> FakeUpstream:
        fake = FakeUpstream(start, fail=getattr(client, "fail_upstream", False), **upstream_options)
        opened.append(fake)
        return fake

    monkeypatch.setattr(GridVoiceClient, "open_stream", open_stream)
    _settings(client).voice_url = "http://voice.test:8096"
    return opened


class LogRecorder:
    def __init__(self) -> None:
        self.records: list[tuple[str, str, dict[str, Any]]] = []

    def __getattr__(self, level: str) -> Any:
        return lambda event, **fields: self.records.append((level, event, fields))


def test_stream_relays_events_and_adds_the_decision(
    client: TestClient, upstreams: list[FakeUpstream]
) -> None:
    with client.websocket_connect("/api/v1/voice/stream") as ws:
        ws.send_json({"type": "start", "language": "en", "context": SCREEN, "thread_id": "t1"})
        assert ws.receive_json() == READY  # relayed unchanged
        ws.send_bytes(b"\x01\x00" * 320)
        ws.send_bytes(b"\x02\x00" * 160)
        # the screen changed before the utterance ended: the latest context is used
        ws.send_json({"type": "context", "context": {"active_feeder": "HLTP-11KV-000002"}})
        ws.send_json({"type": "stop"})
        assert ws.receive_json() == {"type": "partial", "utterance_id": "u1", "text": "run a"}
        final = ws.receive_json()
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1000
    assert final["text"] == "run a load flow" and final["latency_ms"] == 310  # the service's fields stay
    decision = final["decision"]
    assert decision["kind"] == "chat" and decision["command_id"] == "study.load_flow"
    assert decision["chat_text"] == "Run a load flow on feeder HLTP-11KV-000002"
    upstream = upstreams[0]
    assert upstream.start["sample_rate"] == 16000 and upstream.start["language"] == "en"
    assert upstream.start["prompt"].startswith("Grid planning terms: FEEDER ONE, ")
    assert bytes(upstream.audio) == b"\x01\x00" * 320 + b"\x02\x00" * 160
    assert upstream.messages == [{"type": "stop"}] and upstream.closed


def test_stream_routes_finals_with_their_confidence(
    client: TestClient, upstreams: list[FakeUpstream], upstream_options: dict[str, Any]
) -> None:
    """F1: the final's no_speech_prob / avg_logprob reach the router: a doubtful "Yes." confirms nothing."""
    upstream_options.update(final_text="Yes.", final={"no_speech_prob": 0.9, "avg_logprob": -0.35})
    with client.websocket_connect("/api/v1/voice/stream") as ws:
        ws.send_json({"type": "start", "context": SCREEN})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "stop"})
        assert ws.receive_json()["type"] == "partial"
        decision = ws.receive_json()["decision"]
    assert (decision["kind"], decision["low_confidence"], decision["control"]) == ("none", True, "confirm")
    assert decision["say"] == 'Did you say "Yes"?'


def test_stop_relays_until_grid_voice_closes(
    client: TestClient, upstreams: list[FakeUpstream], upstream_options: dict[str, Any]
) -> None:
    """F4: after stop the proxy waits for the last final (here 0.5 s of engine time), then closes with 1000."""
    upstream_options.update(flush_s=0.5, final_text="zoom in")
    with client.websocket_connect("/api/v1/voice/stream") as ws:
        ws.send_json({"type": "start", "context": SCREEN})
        assert ws.receive_json()["type"] == "ready"
        ws.send_bytes(b"\x00\x00" * 160)
        ws.send_json({"type": "stop"})
        ws.send_bytes(b"\x01\x00" * 160)  # audio after stop is dropped
        started = time.perf_counter()
        assert ws.receive_json()["type"] == "partial"
        final = ws.receive_json()
        waited = time.perf_counter() - started
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert final["type"] == "final" and final["decision"]["command_id"] == "zoom.in" and waited >= 0.4
    assert closed.value.code == 1000
    assert upstreams[0].messages == [{"type": "stop"}] and bytes(upstreams[0].audio) == b"\x00\x00" * 160
    assert upstreams[0].closed


def test_stop_flush_is_capped(
    client: TestClient,
    upstreams: list[FakeUpstream],
    upstream_options: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F4: a service that never closes after stop: the finals are relayed, and at the cap the browser gets 1000."""
    monkeypatch.setattr(stream_module, "STOP_FLUSH_S", 0.5)
    upstream_options.update(close=False)
    with client.websocket_connect("/api/v1/voice/stream") as ws:
        ws.send_json({"type": "start", "context": SCREEN})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "stop"})
        assert ws.receive_json()["type"] == "partial"
        assert ws.receive_json()["type"] == "final"
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1000 and upstreams[0].closed


def test_a_browser_leaving_during_the_flush_ends_the_stream(
    client: TestClient,
    upstreams: list[FakeUpstream],
    upstream_options: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stream_module, "STOP_FLUSH_S", 20.0)
    upstream_options.update(close=False, flush_s=10.0)
    started = time.perf_counter()
    with client.websocket_connect("/api/v1/voice/stream") as ws:
        ws.send_json({"type": "start", "context": SCREEN})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "stop"})
        assert ws.receive_json()["type"] == "partial"
    assert upstreams[0].closed and time.perf_counter() - started < 5


@pytest.mark.parametrize("code", ["unauthorised", "busy"])
def test_an_upstream_refusal_is_logged_and_cached(
    client: TestClient,
    upstreams: list[FakeUpstream],
    upstream_options: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    code: str,
) -> None:
    """F2: Gridwright Voice's error before ready is relayed and logged at warning; the status then says browser."""
    recorder = LogRecorder()
    monkeypatch.setattr(stream_module, "log", recorder)
    health_calls: list[int] = []

    async def healthy(self: GridVoiceClient, wait_s: float = 1.5) -> dict[str, Any]:
        health_calls.append(1)
        return {"status": "ok", "model": "base", "loaded": True, "auth": "ok"}

    monkeypatch.setattr(GridVoiceClient, "health", healthy)
    assert client.get("/api/v1/voice/status").json()["engine"] == "gridwright-voice"
    upstream_options.update(refuse=code)
    with client.websocket_connect("/api/v1/voice/stream") as ws:
        ws.send_json({"type": "start", "context": SCREEN})
        refused = ws.receive_json()
        error = ws.receive_json()
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert refused == {"type": "error", "code": code, "message": f"Refused: {code}"}  # relayed unchanged
    assert error["code"] == "engine_unavailable" and "1008" in error["message"] and closed.value.code == 1013
    assert ("warning", "grid voice refused the stream") in [(lvl, ev) for lvl, ev, _ in recorder.records]
    logged = next(f for lvl, ev, f in recorder.records if ev == "grid voice refused the stream")
    assert logged["code"] == code and logged["message"] == f"Refused: {code}"
    status = client.get("/api/v1/voice/status").json()
    assert (status["engine"], status["reachable"], status["error"]) == ("browser", True, code)
    assert status["model"] == "base" and health_calls == [1]  # cached, no new health check


def test_a_refusal_while_opening_is_explained(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """F2: the service closed before start was sent; its error code still reaches the browser and the status."""

    async def refused(self: GridVoiceClient, start: dict[str, Any]) -> Any:
        raise GridVoiceStreamError(
            "Gridwright Voice refused the stream: busy (All 4 sessions in use); close code 1013",
            upstream_code="busy",
            close_code=1013,
        )

    monkeypatch.setattr(GridVoiceClient, "open_stream", refused)
    _settings(client).voice_url = "http://voice.test:8096"
    with client.websocket_connect("/api/v1/voice/stream") as ws:
        ws.send_json({"type": "start"})
        first, second = ws.receive_json(), ws.receive_json()
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert first["code"] == "busy" and second["code"] == "engine_unavailable" and closed.value.code == 1013
    assert "close code 1013" in second["message"]
    assert client.get("/api/v1/voice/status").json()["error"] == "busy"


def test_stream_without_grid_voice(client: TestClient) -> None:
    with client.websocket_connect("/api/v1/voice/stream") as ws:
        ws.send_json({"type": "start", "context": SCREEN})
        error = ws.receive_json()
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert error["type"] == "error" and error["code"] == "engine_unavailable"
    assert "GRIDWRIGHT_VOICE_URL" in error["message"]
    assert closed.value.code == 1013


def test_stream_when_grid_voice_is_down(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def unreachable(self: GridVoiceClient, start: dict[str, Any]) -> Any:
        raise DependencyUnavailableError(
            "The Gridwright Voice stream is not reachable at ws://voice.test:8096/v1/stream"
        )

    monkeypatch.setattr(GridVoiceClient, "open_stream", unreachable)
    _settings(client).voice_url = "http://voice.test:8096"
    with client.websocket_connect("/api/v1/voice/stream") as ws:
        ws.send_json({"type": "start"})
        assert ws.receive_json()["code"] == "engine_unavailable"
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1013


def test_stream_when_grid_voice_breaks_off(client: TestClient, upstreams: list[FakeUpstream]) -> None:
    client.fail_upstream = True  # type: ignore[attr-defined]
    with client.websocket_connect("/api/v1/voice/stream") as ws:
        ws.send_json({"type": "start"})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "stop"})
        assert ws.receive_json()["type"] == "partial"
        error = ws.receive_json()
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert error["code"] == "engine_unavailable" and closed.value.code == 1013
    assert upstreams[0].closed


def test_stream_needs_a_start_message(client: TestClient, upstreams: list[FakeUpstream]) -> None:
    with client.websocket_connect("/api/v1/voice/stream") as ws:
        ws.send_bytes(b"\x00\x00")
        error = ws.receive_json()
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert error["code"] == "bad_request" and closed.value.code == 1008
    assert upstreams == []


def test_stream_checks_the_api_key(client: TestClient, upstreams: list[FakeUpstream]) -> None:
    _settings(client).api_keys = [SecretStr("secret")]
    with pytest.raises(WebSocketDisconnect) as refused, client.websocket_connect("/api/v1/voice/stream"):
        pass
    assert refused.value.code == 1008
    with client.websocket_connect("/api/v1/voice/stream?api_key=secret") as ws:
        ws.send_json({"type": "start"})
        assert ws.receive_json()["type"] == "ready"


# ------------------------------------------------------------------------------------------------ the real client
async def test_grid_voice_client_speaks_the_stream_protocol(test_settings: Settings) -> None:
    """GridVoiceClient against a real WebSocket server (the websockets library, as Gridwright Voice's peer)."""
    seen: list[Any] = []

    async def grid_voice(conn: ServerConnection) -> None:
        seen.append(conn.request.headers.get("X-API-Key") if conn.request else None)
        seen.append(json.loads(await conn.recv()))
        await conn.send(json.dumps(READY))
        async for message in conn:
            if isinstance(message, bytes):
                seen.append(len(message))
            elif json.loads(message)["type"] == "stop":
                await conn.send(json.dumps({**FINAL, "text": "zoom in"}))
                await conn.close(1000)

    async with serve(grid_voice, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        test_settings.voice_url = f"http://127.0.0.1:{port}"
        test_settings.voice_api_key = SecretStr("voice-key")
        stream = await GridVoiceClient(test_settings).open_stream({"sample_rate": 16000, "language": "en"})
        events = stream.events()
        assert (await anext(events))["type"] == "ready"
        await stream.send_audio(b"\x00\x00" * 160)
        await stream.send_json({"type": "stop"})
        rest = [e async for e in events]  # ends when the service closes with 1000
        await stream.close()
    assert [e["type"] for e in rest] == ["final"] and rest[0]["text"] == "zoom in"
    assert seen == ["voice-key", {"type": "start", "sample_rate": 16000, "language": "en"}, 320]


async def _open_and_read(settings: Settings) -> None:
    """Depending on timing the start message fails (open_stream) or the events do: the same error either way."""
    stream = await GridVoiceClient(settings).open_stream({"sample_rate": 16000})
    try:
        async for _ in stream.events():
            pass
    finally:
        await stream.close()


@pytest.mark.parametrize(("close_code", "code"), [(1008, "unauthorised"), (1013, "busy")])
async def test_grid_voice_client_reports_a_refusal(
    test_settings: Settings, close_code: int, code: str
) -> None:
    """A real WebSocket peer that refuses: the error's code and the close code survive into the exception."""

    async def grid_voice(conn: ServerConnection) -> None:
        await conn.send(json.dumps({"type": "error", "code": code, "message": "No"}))
        await conn.close(close_code)

    async with serve(grid_voice, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        test_settings.voice_url = f"http://127.0.0.1:{port}"
        with pytest.raises(GridVoiceStreamError) as failure:
            await _open_and_read(test_settings)
    assert failure.value.upstream_code == code and failure.value.close_code == close_code
    assert f"close code {close_code}" in failure.value.message and code in failure.value.message


async def test_grid_voice_client_closed_before_ready(test_settings: Settings) -> None:
    async def grid_voice(conn: ServerConnection) -> None:
        await conn.recv()
        await conn.close(1000)

    async with serve(grid_voice, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        test_settings.voice_url = f"http://127.0.0.1:{port}"
        stream = await GridVoiceClient(test_settings).open_stream({"sample_rate": 16000})
        with pytest.raises(GridVoiceStreamError, match="closed before it was ready"):
            async for _ in stream.events():
                pass
        await stream.close()


async def test_grid_voice_client_when_nothing_listens(test_settings: Settings) -> None:
    with socket.socket() as probe:  # a free port that nothing listens on
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    test_settings.voice_url = f"http://127.0.0.1:{port}"
    with pytest.raises(DependencyUnavailableError, match="not reachable"):
        await GridVoiceClient(test_settings).open_stream({})
    with pytest.raises(DependencyUnavailableError, match="not reachable"):
        await GridVoiceClient(test_settings).health()
    test_settings.voice_url = None
    with pytest.raises(DependencyUnavailableError, match="GRIDWRIGHT_VOICE_URL"):
        GridVoiceClient(test_settings)
