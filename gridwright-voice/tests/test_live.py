"""A real uvicorn server on a free port (FakeStt, energy VAD): the reference client and the CLI over real sockets."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
import uvicorn
from typer.testing import CliRunner

from gridwright_voice.api import create_app
from gridwright_voice.cli import app as cli
from gridwright_voice.client import speech_end_seconds, stream_audio
from gridwright_voice.config import Settings
from gridwright_voice.stt import FakeStt, SttRunner
from gridwright_voice.vad import EnergyVad
from synth import clip, make_settings, silence, tone, wav_bytes


@contextmanager
def serve(settings: Settings, stt: FakeStt) -> Iterator[str]:
    """The app on a free port in a thread; yields the stream URL."""
    app = create_app(settings, stt=stt, vad_factory=EnergyVad, runner=SttRunner(1))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            pytest.fail("server did not start")
        time.sleep(0.02)
    try:
        yield f"ws://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/v1/stream"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture(scope="module")
def live_url() -> Iterator[str]:
    with serve(make_settings(), FakeStt(text="open feeder ashbrook")) as url:
        yield url


@pytest.fixture(scope="module")
def keyed_url() -> Iterator[str]:
    with serve(make_settings(api_key="right"), FakeStt()) as url:
        yield url


def test_speech_end_is_found_in_a_clip() -> None:
    assert speech_end_seconds(clip(silence(200), tone(700), silence(500))) == pytest.approx(0.9, abs=0.011)
    assert speech_end_seconds(silence(300)) == 0.0
    assert speech_end_seconds(np.zeros(0, dtype=np.float32)) == 0.0


async def test_client_streams_a_clip_and_gets_the_final(live_url: str) -> None:
    audio = clip(silence(200), tone(1000), silence(100))
    report = await stream_audio(live_url, audio, realtime=False, tail_ms=800, hotwords=["busbar"])
    types = [r.event["type"] for r in report.events]
    assert types[0] == "ready"
    assert types[1] == "speech_start"
    assert types[-1] == "final"
    assert report.finals()[0].event["text"] == "open feeder ashbrook"
    assert report.close_code == 1000


async def test_client_in_real_time_measures_from_the_end_of_speech(live_url: str) -> None:
    audio = clip(silence(100), tone(600))
    report = await stream_audio(live_url, audio, realtime=True, frame_ms=40, tail_ms=700)
    latency = report.latency_from_speech_end_ms()
    assert len(latency) == 1
    # the VAD waits silence_ms (500) after the speech; FakeStt answers at once
    assert 450 <= latency[0] < 1500
    assert report.speech_end_s == pytest.approx(report.audio_start_s + 0.7, abs=0.02)


async def test_client_reports_a_refused_stream(keyed_url: str) -> None:
    report = await stream_audio(keyed_url, tone(300), realtime=False, api_key="wrong")
    assert [r.event for r in report.events] == [
        {"type": "error", "code": "unauthorised", "message": "Missing or wrong X-API-Key"}
    ]
    assert report.close_code == 1008
    ok = await stream_audio(keyed_url, clip(tone(600), silence(100)), realtime=False, tail_ms=700, api_key="right")
    assert ok.finals()


def test_cli_stream_command(live_url: str, tmp_path: Path) -> None:
    wav = tmp_path / "cmd.wav"
    wav.write_bytes(wav_bytes(clip(silence(200), tone(900), silence(100))))
    result = CliRunner().invoke(cli, ["stream", str(wav), "--url", live_url, "--no-realtime", "--tail-ms", "800"])
    assert result.exit_code == 0, result.output
    assert "final" in result.output
    assert "open feeder ashbrook" in result.output


def test_cli_help_lists_the_commands() -> None:
    result = CliRunner().invoke(cli, ["--help"])
    assert result.exit_code == 0
    for command in ("serve", "transcribe", "models", "check", "bench", "stream"):
        assert command in result.output
