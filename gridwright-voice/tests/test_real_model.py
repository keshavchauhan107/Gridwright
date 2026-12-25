"""Real Whisper and Silero on synthesised speech. Opt-in: GRIDWRIGHT_VOICE_TEST_REAL=1 (and GRIDWRIGHT_VOICE_TEST_MODEL, default
tiny). Needs the stt extra, the model in GRIDWRIGHT_VOICE_MODELS_DIR (``gridwright-voice models pull tiny``) and the WAVs in
var/samples (see docs/models.md, "Measuring")."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from gridwright_voice.audio import decode_file, float32_to_pcm16le
from gridwright_voice.config import get_settings
from gridwright_voice.events import StartMessage
from gridwright_voice.session import StreamSession
from gridwright_voice.stt import FasterWhisperStt, SttRunner, faster_whisper_installed, options_for
from gridwright_voice.vad import SileroVad
from synth import EventLog, make_settings, silence

SAMPLES = Path(__file__).resolve().parents[1] / "var" / "samples"
MODEL = os.environ.get("GRIDWRIGHT_VOICE_TEST_MODEL", "tiny")
HOTWORDS = ["busbar", "feeder", "breaker", "schematic", "load flow", "overlay", "Ashbrook", "hierarchy"]
PROMPT = "Voice commands for a grid planning app: open feeder Ashbrook, switch to schematic, add a busbar."

pytestmark = [
    pytest.mark.real_model,
    pytest.mark.skipif(os.environ.get("GRIDWRIGHT_VOICE_TEST_REAL") != "1", reason="set GRIDWRIGHT_VOICE_TEST_REAL=1"),
    pytest.mark.skipif(not faster_whisper_installed(), reason="needs the stt extra"),
    pytest.mark.skipif(not (SAMPLES / "switch_to_schematic.wav").exists(), reason="no samples in var/samples"),
]


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


@pytest.fixture(scope="module")
def engine() -> FasterWhisperStt:
    settings = make_settings(model=MODEL, device="cpu", models_dir=get_settings().models_dir)
    stt = FasterWhisperStt(settings)
    stt.load()
    return stt


@pytest.mark.parametrize("name", ["switch_to_schematic", "run_a_load_flow", "add_a_horizontal_busbar"])
def test_file_transcription(engine: FasterWhisperStt, name: str) -> None:
    result = engine.transcribe(
        decode_file(SAMPLES / f"{name}.wav"), options_for(make_settings(), "en", PROMPT, HOTWORDS)
    )
    assert words(result.text) == name.split("_")
    assert result.avg_logprob is not None and result.avg_logprob > -1.0


async def test_stream_with_silero(engine: FasterWhisperStt, server_event_validator: Draft202012Validator) -> None:
    log = EventLog(server_event_validator)
    session = StreamSession(
        start=StartMessage(type="start", language="en", prompt=PROMPT, hotwords=HOTWORDS),
        settings=make_settings(partial_interval_ms=0),
        stt=engine,
        runner=SttRunner(workers=1),
        vad=SileroVad(),
        emit=log,
    )
    audio = decode_file(SAMPLES / "open_feeder_ashbrook.wav")
    pcm = float32_to_pcm16le(audio) + float32_to_pcm16le(silence(900))
    for i in range(0, len(pcm), 1280):
        await session.feed(pcm[i : i + 1280])
    await session.stop()
    finals = log.of("final")
    assert len(finals) == 1
    assert words(finals[0]["text"]) == ["open", "feeder", "ashbrook"]
