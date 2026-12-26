"""The FastAPI app with FakeStt and the energy VAD: HTTP, auth, and WS /v1/stream through TestClient."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from starlette.websockets import WebSocketDisconnect
from structlog.testing import capture_logs

from gridwright_voice.api import create_app
from gridwright_voice.audio import float32_to_pcm16le
from gridwright_voice.config import Settings
from gridwright_voice.errors import EngineUnavailable
from gridwright_voice.stt import FakeStt, SttRunner, TranscribeOptions, Transcription
from gridwright_voice.vad import EnergyVad
from synth import clip, make_settings, silence, tone, wav_bytes

KEY = "s3cret"
SPEECH = clip(silence(300), tone(1200), silence(900))


class BrokenStt(FakeStt):
    """An engine whose model cannot load (missing download, bad CUDA)."""

    @property
    def loaded(self) -> bool:
        return False

    def load(self) -> None:
        raise EngineUnavailable("Could not load model 'small': no such file")

    def transcribe(self, audio: np.ndarray, options: TranscribeOptions) -> Transcription:
        self.load()
        raise AssertionError("unreachable")


def make_client(settings: Settings, stt: Any) -> TestClient:
    return TestClient(create_app(settings, stt=stt, vad_factory=EnergyVad, runner=SttRunner(workers=0)))


@pytest.fixture
def client(fake_stt: FakeStt) -> Iterator[TestClient]:
    with make_client(make_settings(), fake_stt) as c:
        yield c


@pytest.fixture
def keyed(fake_stt: FakeStt) -> Iterator[TestClient]:
    with make_client(make_settings(api_key=KEY), fake_stt) as c:
        yield c


def pcm_frames(audio: np.ndarray, ms: int = 40) -> list[bytes]:
    step = 16 * ms
    return [float32_to_pcm16le(audio[i : i + step]) for i in range(0, len(audio), step)]


def receive_until_closed(ws: Any) -> tuple[list[dict[str, Any]], int]:
    events: list[dict[str, Any]] = []
    while True:
        try:
            events.append(ws.receive_json())
        except WebSocketDisconnect as exc:
            return events, exc.code


# --- HTTP ---------------------------------------------------------------------------------------------------------


def test_health_is_open_and_describes_the_engine(keyed: TestClient) -> None:
    body = keyed.get("/health").json()
    assert body["status"] == "ok"
    assert (body["model"], body["device"], body["vad"]) == ("fake", "cpu", "energy")
    assert body["loaded"] is True
    assert body["sessions"] == 0
    assert body["max_sessions"] == 4
    assert body["partials"] is True


def test_health_says_when_no_key_is_needed(client: TestClient) -> None:
    assert client.get("/health").json()["auth"] == "not_required"
    assert client.get("/health", headers={"X-API-Key": "anything"}).json()["auth"] == "not_required"


@pytest.mark.parametrize(
    ("headers", "params", "auth"),
    [
        ({}, {}, "invalid"),
        ({"X-API-Key": "wrong"}, {}, "invalid"),
        ({"X-API-Key": KEY}, {}, "ok"),
        ({}, {"api_key": KEY}, "ok"),
    ],
)
def test_health_judges_the_key_but_is_never_rejected(
    keyed: TestClient, headers: dict[str, str], params: dict[str, str], auth: str
) -> None:
    resp = keyed.get("/health", headers=headers, params=params)
    assert resp.status_code == 200
    body = resp.json()
    assert body["auth"] == auth
    assert (body["status"], body["loaded"]) == ("ok", True)


def test_models_list_marks_the_active_model(client: TestClient) -> None:
    body = client.get("/v1/models").json()
    assert body["object"] == "list"
    active = [m for m in body["data"] if m["active"]]
    assert [m["id"] for m in active] == ["fake"]
    assert active[0]["loaded"] is True
    assert {"small", "large-v3-turbo"} <= {m["id"] for m in body["data"]}


def test_auth_by_header_or_query_parameter(keyed: TestClient, error_body_validator: Draft202012Validator) -> None:
    missing = keyed.get("/v1/models")
    assert missing.status_code == 401
    error_body_validator.validate(missing.json())
    assert missing.json()["error"] == "unauthorised"
    assert keyed.get("/v1/models", headers={"X-API-Key": "wrong"}).status_code == 401
    assert keyed.get("/v1/models", headers={"X-API-Key": KEY}).status_code == 200
    assert keyed.get("/v1/models", params={"api_key": KEY}).status_code == 200


def upload(client: TestClient, audio: np.ndarray | bytes, **form: str) -> Any:
    data = audio if isinstance(audio, bytes) else wav_bytes(audio)
    return client.post("/v1/audio/transcriptions", files={"file": ("clip.wav", data, "audio/wav")}, data=form)


def test_transcription_json(client: TestClient, fake_stt: FakeStt) -> None:
    resp = upload(client, tone(800), model="whisper-1")
    assert resp.status_code == 200
    assert resp.json() == {"text": "switch to schematic"}
    assert fake_stt.calls[-1].samples == 800 * 16


def test_transcription_text(client: TestClient) -> None:
    resp = upload(client, tone(500), response_format="text")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert resp.text == "switch to schematic"


def test_transcription_verbose_json_follows_the_contract(
    client: TestClient, fake_stt: FakeStt, transcription_validator: Draft202012Validator
) -> None:
    resp = upload(
        client, tone(1000), response_format="verbose_json", language="hi", prompt="grid", hotwords="busbar, RMU ,"
    )
    body = resp.json()
    transcription_validator.validate(body)
    assert body["language"] == "hi"
    assert body["duration"] == 1.0
    assert body["model"] == "fake"
    assert body["segments"][0]["text"] == "switch to schematic"
    options = fake_stt.calls[-1].options
    assert (options.language, options.prompt, options.hotwords) == ("hi", "grid", ("busbar", "RMU"))


@pytest.mark.parametrize(
    ("form", "status", "code"),
    [
        ({"response_format": "srt"}, 422, "invalid_request"),
        ({"language": "xx"}, 422, "invalid_request"),
    ],
)
def test_transcription_rejects_bad_options(
    client: TestClient, error_body_validator: Draft202012Validator, form: dict[str, str], status: int, code: str
) -> None:
    resp = upload(client, tone(300), **form)
    assert resp.status_code == status
    error_body_validator.validate(resp.json())
    assert resp.json()["error"] == code


def test_transcription_rejects_bad_files(client: TestClient, error_body_validator: Draft202012Validator) -> None:
    garbage = upload(client, b"definitely not audio" * 20)
    assert garbage.status_code == 400
    assert garbage.json()["error"] == "bad_audio"
    empty = upload(client, b"")
    assert empty.status_code == 422
    missing = client.post("/v1/audio/transcriptions", data={"model": "whisper-1"})
    assert missing.status_code == 422
    for resp in (garbage, empty, missing):
        error_body_validator.validate(resp.json())


def test_engine_that_cannot_load_is_503_and_health_is_degraded() -> None:
    with make_client(make_settings(preload=True), BrokenStt()) as c:
        health = c.get("/health").json()
        assert health["status"] == "degraded"
        assert "no such file" in health["error"]
        resp = upload(c, tone(300))
        assert resp.status_code == 503
        assert resp.json()["error"] == "engine_unavailable"


def test_preload_warms_up_and_measures_the_engine(fake_stt: FakeStt) -> None:
    with make_client(make_settings(preload=True), fake_stt) as c:
        assert len(fake_stt.calls) == 1  # the warm-up
        assert c.get("/health").json()["inference_ms"] is not None


# --- WS /v1/stream ------------------------------------------------------------------------------------------------


def test_stream_flow(client: TestClient, server_event_validator: Draft202012Validator, fake_stt: FakeStt) -> None:
    with client.websocket_connect("/v1/stream") as ws:
        ws.send_json({"type": "start", "sample_rate": 16000, "language": "en", "prompt": "p", "hotwords": ["busbar"]})
        ready = ws.receive_json()
        assert ready["type"] == "ready"
        assert (ready["model"], ready["device"], ready["language"], ready["sample_rate"]) == (
            "fake",
            "cpu",
            "en",
            16000,
        )
        for frame in pcm_frames(SPEECH):
            ws.send_bytes(frame)
        ws.send_json({"type": "stop"})
        events, code = receive_until_closed(ws)
    assert code == 1000
    for event in [ready, *events]:
        server_event_validator.validate(event)
    types = [e["type"] for e in events]
    assert types[0] == "speech_start"
    assert types[-2:] == ["speech_end", "final"]
    assert set(types) <= {"speech_start", "partial", "speech_end", "final"}
    final = events[-1]
    assert final["text"] == "switch to schematic"
    assert final["utterance_id"] == "u1"
    assert final["end_ms"] - final["start_ms"] == final["audio_ms"]
    assert fake_stt.calls[-1].options.hotwords == ("busbar",)
    assert client.get("/health").json()["sessions"] == 0


def test_stream_stop_flushes_speech_without_trailing_silence(client: TestClient) -> None:
    with client.websocket_connect("/v1/stream") as ws:
        ws.send_json({"type": "start"})
        assert ws.receive_json()["type"] == "ready"
        for frame in pcm_frames(clip(silence(200), tone(900))):
            ws.send_bytes(frame)
        ws.send_json({"type": "stop"})
        events, code = receive_until_closed(ws)
    assert code == 1000
    assert [e["type"] for e in events][-1] == "final"


def test_stream_reset_and_bad_messages_keep_the_stream_open(client: TestClient) -> None:
    with client.websocket_connect("/v1/stream") as ws:
        ws.send_json({"type": "start"})
        ws.receive_json()
        for frame in pcm_frames(tone(600)):
            ws.send_bytes(frame)
        ws.send_json({"type": "reset"})
        ws.send_json({"type": "context", "context": {}})
        ws.send_text("not json")
        ws.send_json({"type": "start"})
        for frame in pcm_frames(silence(700)):
            ws.send_bytes(frame)
        ws.send_json({"type": "stop"})
        events, code = receive_until_closed(ws)
    assert code == 1000
    assert [e["type"] for e in events] == ["speech_start", "error", "error", "error"]
    assert {e["code"] for e in events if e["type"] == "error"} == {"protocol_error"}


@pytest.mark.parametrize("how", ["header", "query"])
def test_stream_auth(keyed: TestClient, how: str) -> None:
    if how == "header":
        ctx = keyed.websocket_connect("/v1/stream", headers={"X-API-Key": KEY})
    else:
        ctx = keyed.websocket_connect(f"/v1/stream?api_key={KEY}")
    with ctx as ws:
        ws.send_json({"type": "start"})
        assert ws.receive_json()["type"] == "ready"


def test_stream_without_key_gets_an_error_and_close(keyed: TestClient) -> None:
    with keyed.websocket_connect("/v1/stream") as ws:
        events, code = receive_until_closed(ws)
    assert events == [{"type": "error", "code": "unauthorised", "message": "Missing or wrong X-API-Key"}]
    assert code == 1008


def failures(logs: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [e for e in logs if e["event"] == "stream_failed"]


def test_refused_stream_is_logged_at_warning_with_the_code(keyed: TestClient) -> None:
    with capture_logs() as logs, keyed.websocket_connect("/v1/stream") as ws:
        receive_until_closed(ws)
    (entry,) = failures(logs)
    assert entry["log_level"] == "warning"
    assert (entry["code"], entry["message"], entry["close_code"]) == (
        "unauthorised",
        "Missing or wrong X-API-Key",
        1008,
    )


def test_stream_that_fails_after_start_is_logged_too() -> None:
    # The client first: its lifespan configures logging, and the capture must wrap that configuration.
    with (
        make_client(make_settings(), BrokenStt()) as c,
        capture_logs() as logs,
        c.websocket_connect("/v1/stream") as ws,
    ):
        ws.send_json({"type": "start"})
        receive_until_closed(ws)
    (entry,) = failures(logs)
    assert (entry["log_level"], entry["code"], entry["close_code"]) == ("warning", "engine_unavailable", 1013)
    assert "no such file" in entry["message"]


@pytest.mark.parametrize(
    ("first", "code", "close"),
    [
        (b"\x00\x00", "protocol_error", 1002),
        ({"type": "stop"}, "protocol_error", 1002),
        ({"type": "start", "sample_rate": 4000}, "invalid_request", 1008),
        ({"type": "start", "language": "fr"}, "invalid_request", 1008),
        ({"type": "hello"}, "protocol_error", 1002),
    ],
)
def test_stream_needs_a_valid_start_first(client: TestClient, first: Any, code: str, close: int) -> None:
    with client.websocket_connect("/v1/stream") as ws:
        if isinstance(first, bytes):
            ws.send_bytes(first)
        else:
            ws.send_json(first)
        events, close_code = receive_until_closed(ws)
    assert [e["code"] for e in events] == [code]
    assert close_code == close


def test_stream_is_busy_beyond_max_sessions(fake_stt: FakeStt) -> None:
    with (
        make_client(make_settings(max_sessions=1), fake_stt) as c,
        c.websocket_connect("/v1/stream") as first,
    ):
        first.send_json({"type": "start"})
        assert first.receive_json()["type"] == "ready"
        with c.websocket_connect("/v1/stream") as second:
            events, code = receive_until_closed(second)
        assert events[0]["code"] == "busy"
        assert code == 1013


def test_stream_engine_unavailable_closes_with_1013() -> None:
    with make_client(make_settings(), BrokenStt()) as c, c.websocket_connect("/v1/stream") as ws:
        ws.send_json({"type": "start"})
        events, code = receive_until_closed(ws)
    assert events[0]["code"] == "engine_unavailable"
    assert code == 1013
