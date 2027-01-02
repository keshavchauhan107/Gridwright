"""Replies read aloud (docs/voice-agent.md section 9): what a decision tells the browser to say, the voice of the speech
service, and the app's own words in the microphone, which are not taken for the user's. The wording itself is tested in
test_voice_aloud.py."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.main import create_app
from gridwright.services.gridwright_voice_client import GridVoiceClient, SpokenAudio
from gridwright.store.memory import MemoryStore
from gridwright.voice.aloud import aloud
from gridwright.voice.catalogue import builtin_catalogue
from gridwright.voice.runtime import VoiceRuntime
from gridwright.voice.toolbox import REPLIES
from tests.unit.test_voice_agent import SCREEN, FakeLLM, _wire, calls

ANSWER = "S 7 is the longest line, 840 metres."
MS = b"\x07\x00" * 16  # a millisecond of audio


@pytest.fixture
def client(
    test_settings: Settings, seeded_store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    test_settings.voice_url = "http://voice.test:8096"
    test_settings.voice_api_key = None
    test_settings.voice_agent = "llm_first"
    monkeypatch.setattr(VoiceRuntime, "wake_voice", lambda self: None)
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        yield c


def _services(client: TestClient) -> Any:
    return cast(Any, client.app).state.services


# ------------------------------------------------------------------------------------------------ in the decision
def test_a_decision_says_what_to_read_aloud(client: TestClient) -> None:
    _wire(client, FakeLLM(calls(("answer", {"text": "B2 is closed."}))))
    said = client.post(
        "/api/v1/voice/route", json={"text": "is the breaker closed", "context": SCREEN}
    ).json()
    assert (said["say"], said["speak"]) == ("B2 is closed.", "B 2 is closed.")
    seen = client.post("/api/v1/voice/route", json={"text": "zoom in", "context": SCREEN}).json()
    assert (seen["say"], seen["speak"]) == ("Zooming in", None)


def test_replies_can_be_switched_off_for_everyone(client: TestClient) -> None:
    assert client.get("/api/v1/voice/status").json()["replies"] is True
    _services(client).settings.voice_replies = False
    _wire(client, FakeLLM(calls(("answer", {"text": "B2 is closed."}))))
    said = client.post(
        "/api/v1/voice/route", json={"text": "is the breaker closed", "context": SCREEN}
    ).json()
    assert (said["say"], said["speak"]) == ("B2 is closed.", None)
    assert client.post("/api/v1/voice/speak", json={"text": "Hello"}).status_code == 503


@pytest.mark.parametrize("how", list(REPLIES))
def test_the_model_switches_the_voice_in_any_words(client: TestClient, how: str) -> None:
    control, say = REPLIES[how]
    _wire(client, FakeLLM(calls(("replies", {"how": how}))))
    body = {"text": "something about your voice in other words", "context": SCREEN}
    d = client.post("/api/v1/voice/route", json=body).json()
    assert (d["kind"], d["control"], d["say"], d["tier"]) == ("control", control, say, 4)
    assert d["speak"] == ("I answer aloud now." if how == "aloud" else None)
    # the catalogue shows the same for its own wordings
    commands = [c for c in builtin_catalogue().commands if c.control == control]
    assert [c.say for c in commands] == [say]


def test_the_voice_is_switched_along_with_something_else(client: TestClient) -> None:
    _wire(client, FakeLLM(calls(("zoom", {"step": "in"}), ("replies", {"how": "silent"}))))
    body = {"text": "a bit closer, and no more talking please", "context": SCREEN}
    d = client.post("/api/v1/voice/route", json=body).json()
    assert (d["kind"], d["control"]) == ("ui", "speak_off") and d["actions"] == [
        {"type": "zoom", "zoom": "in"}
    ]
    assert d["say"].startswith("Zoomed in · Replies are silent")


def test_the_voice_is_not_switched_on_words_that_are_not_sure(client: TestClient) -> None:
    for how in REPLIES:
        _wire(client, FakeLLM(calls(("replies", {"how": how}))))
        body = {"text": "something about your voice", "context": SCREEN, "avg_logprob": -2.0}
        d = client.post("/api/v1/voice/route", json=body).json()
        assert (d["kind"], d["low_confidence"], d["speak"]) == ("none", True, None), how


@pytest.mark.parametrize(
    ("said", "control"),
    [
        ("talk to me", "speak_on"),
        ("Turn on the voice, please.", "speak_on"),
        ("Be quiet!", "speak_off"),
        ("turn off the voice", "speak_off"),
        ("stop reading the answers", "speak_off"),
        ("Say that again.", "repeat"),
        ("what did you say?", "repeat"),
        # what these meant before is as it was
        ("stop", "cancel"),
        ("stop listening", "stop"),
        ("turn off voice control", "stop"),
        ("mute", "stop"),
    ],
)
def test_the_voice_is_switched_in_words(client: TestClient, said: str, control: str) -> None:
    llm = FakeLLM()
    _wire(client, llm)
    decision = client.post("/api/v1/voice/route", json={"text": said, "context": SCREEN}).json()
    assert (decision["kind"], decision["control"]) == ("control", control)
    assert decision["speak"] == ("I answer aloud now." if control == "speak_on" else None)
    assert llm.calls == []


def test_the_gist_of_a_chat_answer(client: TestClient) -> None:
    text = "**Done.** The losses fell to 3.1 %.\n\n| Line | Loss |\n|---|---|\n| S7 | 2 kW |\n| S8 | 1 kW |"
    assert client.post("/api/v1/voice/gist", json={"text": text}).json() == {
        "speak": "Done. The losses fell to 3.1 percent. The details are in the chat."
    }
    assert client.post("/api/v1/voice/gist", json={"text": ""}).json() == {"speak": ""}
    assert client.portal is not None
    feeder = client.portal.call(_services(client).store.hierarchy).feeders[0]
    told = client.post(
        "/api/v1/voice/gist", json={"text": f"Load flow on {feeder.code}: no problems."}
    ).json()
    assert feeder.name and told == {"speak": f"Load flow on {aloud(feeder.name)[:-1]}: no problems."}


# ------------------------------------------------------------------------------------------------ the voice
def _service(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def _all(audio: SpokenAudio) -> bytes:
    return b"".join([chunk async for chunk in audio.chunks])


async def test_the_service_reads_a_text_aloud(test_settings: Settings) -> None:
    asked: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, content=b"\x01\x00\x02\x00", headers={"X-Sample-Rate": "22050"})

    test_settings.voice_url = "http://voice.test:8096"
    audio = await GridVoiceClient(test_settings, _service(handler)).speech("Added a line.")
    assert (audio.sample_rate, await _all(audio)) == (22050, b"\x01\x00\x02\x00")
    assert str(asked[0].url) == "http://voice.test:8096/v1/audio/speech"
    assert httpx.Response(200, content=asked[0].content).json() == {
        "input": "Added a line.",
        "response_format": "pcm",
    }


@pytest.mark.parametrize("status", [503, 404, 401])
async def test_a_service_without_a_voice(test_settings: Settings, status: int) -> None:
    test_settings.voice_url = "http://voice.test:8096"
    client = _service(lambda request: httpx.Response(status, json={"error": "engine_unavailable"}))
    with pytest.raises(DependencyUnavailableError, match=str(status)):
        await GridVoiceClient(test_settings, client).speech("Added a line.")


async def test_a_service_that_is_down_has_no_voice(test_settings: Settings) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    test_settings.voice_url = "http://voice.test:8096"
    with pytest.raises(DependencyUnavailableError, match="not reachable"):
        await GridVoiceClient(test_settings, _service(refuse)).speech("Added a line.")


async def _chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


def test_the_browser_gets_the_samples(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def speech(self: GridVoiceClient, text: str) -> SpokenAudio:
        return SpokenAudio(24_000, _chunks(text.encode(), b"!!"))

    monkeypatch.setattr(GridVoiceClient, "speech", speech)
    answer = client.post("/api/v1/voice/speak", json={"text": "Done"})
    assert (answer.status_code, answer.content) == (200, b"Done!!")
    assert answer.headers["content-type"] == "audio/pcm"
    assert answer.headers["x-sample-rate"] == "24000"
    assert client.post("/api/v1/voice/speak", json={"text": ""}).status_code == 422
    assert client.post("/api/v1/voice/speak", json={"text": "x" * 1001}).status_code == 422


def test_without_a_voice_the_browser_is_told(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def speech(self: GridVoiceClient, text: str) -> SpokenAudio:
        raise DependencyUnavailableError("No voice")

    monkeypatch.setattr(GridVoiceClient, "speech", speech)
    assert client.post("/api/v1/voice/speak", json={"text": "Done"}).status_code == 503
    _services(client).settings.voice_url = None
    assert client.post("/api/v1/voice/speak", json={"text": "Done"}).status_code == 503


async def test_the_voice_is_woken_once(services: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[str] = []
    there = False

    async def speech(self: GridVoiceClient, text: str) -> SpokenAudio:
        said.append(text)
        if not there:
            raise DependencyUnavailableError("The voice is being downloaded")
        return SpokenAudio(24_000, _chunks(b"\x00\x00"))

    monkeypatch.setattr(GridVoiceClient, "speech", speech)
    runtime = VoiceRuntime(services)
    services.settings.voice_url = None
    runtime.wake_voice()
    assert said == []  # there is no service

    async def wake() -> None:
        runtime.wake_voice()
        if runtime._waking is not None:
            await asyncio.wait({runtime._waking})

    services.settings.voice_url = "http://voice.test:8096"
    await wake()
    there = True
    await wake()  # it was not there yet: asked again with the next stream
    await wake()
    assert len(said) == 2
    await runtime.aclose()


# ------------------------------------------------------------------------------------------------ the app's own words
class Room:
    """Gridwright Voice in a room where the app speaks: it hears what the test puts into ``heard`` for each ``reset`` the
    browser sends (which this stand-in takes for the end of an utterance)."""

    def __init__(self, heard: list[tuple[str, float, float]]) -> None:
        self.heard = heard
        self.queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.queue.put_nowait(
            {
                "type": "ready",
                "session_id": "s1",
                "model": "small",
                "device": "cpu",
                "language": "en",
                "sample_rate": 16000,
            }
        )
        self.n = 0

    async def send_json(self, message: dict[str, Any]) -> None:
        if message["type"] == "stop":
            await self.queue.put(None)
            return
        text, start, end = self.heard.pop(0)
        self.n += 1
        span = {"utterance_id": f"u{self.n}", "start_ms": start, "end_ms": end}
        await self.queue.put({"type": "partial", "utterance_id": f"u{self.n}", "text": text})
        await self.queue.put({"type": "speech_end", **span})
        await self.queue.put(
            {"type": "final", **span, "text": text, "language": "en", "audio_ms": end - start, "latency_ms": 1,
             "avg_logprob": -0.2, "no_speech_prob": 0.01}
        )  # fmt: skip

    async def send_audio(self, data: bytes) -> None:
        pass

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        while (event := await self.queue.get()) is not None:
            yield event

    async def close(self) -> None:
        pass


@pytest.fixture
def room(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[dict[str, Any]]]:
    """The events of a stream in which the app reads ``ANSWER`` from 1 s on (until ``silent_at``) and hears ``heard``."""

    def run(heard: tuple[str, float, float], *, silent_at: int | None = None) -> list[dict[str, Any]]:
        async def open_stream(self: GridVoiceClient, start: dict[str, Any]) -> Room:
            return Room([heard])

        monkeypatch.setattr(GridVoiceClient, "open_stream", open_stream)
        events: list[dict[str, Any]] = []
        with client.websocket_connect("/api/v1/voice/stream") as ws:
            ws.send_json({"type": "start", "context": SCREEN, "replies": True})
            assert ws.receive_json()["type"] == "ready"
            ws.send_bytes(MS * 1000)
            ws.send_json({"type": "speaking", "text": ANSWER})
            if silent_at is not None:
                ws.send_bytes(MS * (silent_at - 1000))
                ws.send_json({"type": "speaking", "text": None})
            ws.send_json({"type": "reset"})
            while not events or events[-1]["type"] != "final":
                events.append(ws.receive_json())
        return events

    return run


def test_the_apps_own_words_do_nothing(client: TestClient, room: Any) -> None:
    llm = FakeLLM(calls(("set_view", {"view": "schematic"})))
    _wire(client, llm)
    events = room(("S7 is the longest line, 840 meters.", 1000, 4500))
    assert [e["type"] for e in events] == ["speech_end", "final"]  # not shown as words of the user either
    final = events[-1]
    assert (final["text"], final["decision"]["kind"], final["decision"]["say"]) == ("", "none", None)
    assert llm.calls == []


def test_an_interruption_is_decided_on_its_words(client: TestClient, room: Any) -> None:
    """Said over the voice: the clip has both in it, so the model is asked about the transcript only."""
    llm = FakeLLM(calls(("set_view", {"view": "schematic"})))
    _wire(client, llm)
    events = room(("show the one line drawing instead", 1200, 3800), silent_at=2000)
    assert [e["type"] for e in events] == [
        "partial",
        "speech_end",
        "final",
    ]  # no answer to the audio in between
    decision = events[-1]["decision"]
    assert decision["actions"] == [{"type": "set_view", "view": "schematic"}]
    assert len(llm.calls) == 1
    assert "one line drawing" in llm.user_text()


def test_the_apps_words_in_front_of_the_users_are_cut_off(client: TestClient, room: Any) -> None:
    _wire(client, FakeLLM())
    final = room(("is the longest line, zoom in", 1200, 4500), silent_at=2500)[-1]
    assert final["text"] == "zoom in"
    assert final["decision"]["actions"] == [{"type": "zoom", "zoom": "in"}]


def test_after_the_voice_the_same_words_are_the_users(client: TestClient, room: Any) -> None:
    llm = FakeLLM(calls(("answer", {"text": "Yes."})))
    _wire(client, llm)
    final = room(("the longest line", 3000, 4500), silent_at=2000)[-1]
    assert final["text"] == "the longest line"
    assert final["decision"]["say"] == "Yes."


def test_the_browsers_recogniser_hears_the_app_too(client: TestClient) -> None:
    llm = FakeLLM()
    _wire(client, llm)
    body = {"text": "the longest line 840 metres", "context": SCREEN, "speaking": ANSWER}
    assert client.post("/api/v1/voice/route", json=body).json()["kind"] == "none"
    assert llm.calls == []
    body["text"] = "zoom in"
    assert client.post("/api/v1/voice/route", json=body).json()["actions"] == [{"type": "zoom", "zoom": "in"}]
