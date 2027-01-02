"""The stream contract: the JSON Schema, the typed models, the design doc and what the service actually emits agree."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pytest
from jsonschema import Draft202012Validator
from pydantic import BaseModel

from gridwright_voice import errors
from gridwright_voice.audio import float32_to_pcm16le
from gridwright_voice.events import (
    ErrorEvent,
    FinalEvent,
    PartialEvent,
    ReadyEvent,
    ResetMessage,
    SpeechEndEvent,
    SpeechStartEvent,
    StartMessage,
    StopMessage,
)
from gridwright_voice.session import StreamSession
from gridwright_voice.stt import FakeStt, SttRunner
from gridwright_voice.vad import EnergyVad
from synth import CONTRACTS, EventLog, make_settings, silence, tone

DESIGN = Path(__file__).resolve().parents[2] / "docs" / "voice-control.md"
STREAM = json.loads((CONTRACTS / "stream-events.schema.json").read_text(encoding="utf-8"))
TRANSCRIPTION = json.loads((CONTRACTS / "transcription.schema.json").read_text(encoding="utf-8"))

SERVER_MODELS: dict[str, type[BaseModel]] = {
    "Ready": ReadyEvent,
    "SpeechStart": SpeechStartEvent,
    "Partial": PartialEvent,
    "SpeechEnd": SpeechEndEvent,
    "Final": FinalEvent,
    "Error": ErrorEvent,
}
CLIENT_MODELS: dict[str, type[BaseModel]] = {"Start": StartMessage, "Stop": StopMessage, "Reset": ResetMessage}
LANGUAGES: list[Literal["en", "hi", "auto"]] = ["en", "hi", "auto"]


def test_schemas_are_valid_json_schema() -> None:
    Draft202012Validator.check_schema(STREAM)
    Draft202012Validator.check_schema(TRANSCRIPTION)


@pytest.mark.parametrize("name", sorted(SERVER_MODELS))
def test_server_event_models_match_the_schema(name: str) -> None:
    definition = STREAM["$defs"][name]
    fields = set(SERVER_MODELS[name].model_fields)
    assert fields == set(definition["properties"])
    assert set(definition["required"]) == fields  # every field is always sent
    assert definition["additionalProperties"] is False


@pytest.mark.parametrize("name", sorted(CLIENT_MODELS))
def test_client_message_models_match_the_schema(name: str) -> None:
    assert set(CLIENT_MODELS[name].model_fields) == set(STREAM["$defs"][name]["properties"])


def test_design_doc_table_matches_the_schema() -> None:
    """Section 7.2 of docs/voice-control.md is binding: its event table and the schema must list the same fields."""
    if not DESIGN.exists():
        pytest.skip("design doc not found (gridwright-voice outside the repo)")
    text = DESIGN.read_text(encoding="utf-8")
    section = text[text.index("### 7.2") : text.index("## 8.")]
    rows = re.findall(r"^\| `(\w+)` \| (.+?) \|$", section, flags=re.MULTILINE)
    assert rows, "no event table found in section 7.2"
    by_type = {d["properties"]["type"]["const"]: d for d in (STREAM["$defs"][n] for n in SERVER_MODELS)}
    for event_type, fields_cell in rows:
        doc_fields = set(re.findall(r"`(\w+)`", fields_cell)) - {"GRIDWRIGHT_VOICE_PARTIAL_INTERVAL_MS"}
        assert doc_fields == set(by_type[event_type]["required"]) - {"type"}, event_type
    assert {r[0] for r in rows} == set(by_type)


def test_examples_from_the_design_doc_validate(client_message_validator: Draft202012Validator) -> None:
    for message in (
        {"type": "start", "sample_rate": 16000, "language": "en", "prompt": "...", "hotwords": ["busbar"]},
        {"type": "stop"},
        {"type": "reset"},
    ):
        client_message_validator.validate(message)


def test_every_error_code_is_in_the_contracts() -> None:
    codes = {cls.code for cls in errors.VoiceError.__subclasses__()}
    stream_codes = set(STREAM["$defs"]["Error"]["properties"]["code"]["enum"])
    http_codes = set(TRANSCRIPTION["$defs"]["Error"]["properties"]["error"]["enum"])
    assert codes - {"speech_failed"} == stream_codes  # that one is HTTP only
    assert http_codes <= codes
    assert {"busy", "protocol_error"} & http_codes == set()  # stream-only


@pytest.mark.parametrize("seed", range(12))
async def test_random_streams_only_emit_contract_events(
    seed: int, server_event_validator: Draft202012Validator
) -> None:
    rng = np.random.default_rng(seed)
    parts = []
    for _ in range(int(rng.integers(2, 7))):
        parts.append(tone(float(rng.integers(30, 2500)), freq=float(rng.integers(150, 900))))
        parts.append(silence(float(rng.integers(30, 1200))))
    audio = np.concatenate(parts)
    log = EventLog(server_event_validator)
    settings = make_settings(
        max_utterance_s=float(rng.choice([1.5, 15.0])), partial_interval_ms=int(rng.choice([0, 300, 600]))
    )
    session = StreamSession(
        start=StartMessage(type="start", language=LANGUAGES[int(rng.integers(0, 3))]),
        settings=settings,
        stt=FakeStt(text=lambda a: "x" * (len(a) // 8000)),
        runner=SttRunner(workers=0),
        vad=EnergyVad(),
        emit=log,
    )
    await log(session.ready_event())
    pcm = float32_to_pcm16le(audio)
    i = 0
    while i < len(pcm):
        n = int(rng.integers(1, 4000))
        await session.feed(pcm[i : i + n])
        i += n
    await session.stop()
    # each utterance: one speech_start, then partials, then one speech_end, then one final; ids in order
    starts = [e["utterance_id"] for e in log.of("speech_start")]
    ends = [e["utterance_id"] for e in log.of("speech_end")]
    finals = [e["utterance_id"] for e in log.of("final")]
    assert starts == ends == finals
    assert finals == [f"u{k + 1}" for k in range(len(finals))]
    seen_end: dict[str, dict[str, Any]] = {}
    for event in log.events:
        if event["type"] == "speech_end":
            seen_end[event["utterance_id"]] = event
        if event["type"] == "partial":
            assert event["utterance_id"] not in seen_end  # no partial once the end is detected
        if event["type"] == "final":
            end = seen_end[event["utterance_id"]]  # speech_end comes first, with the same span
            assert (event["start_ms"], event["end_ms"]) == (end["start_ms"], end["end_ms"])
            assert event["end_ms"] - event["start_ms"] == event["audio_ms"]


def contract_example(name: str) -> dict[str, Any]:
    return {
        "Ready": {
            "type": "ready",
            "session_id": "a",
            "model": "small",
            "device": "cpu",
            "language": "en",
            "sample_rate": 16000,
        },
        "Final": {
            "type": "final",
            "utterance_id": "u3",
            "text": "",
            "language": "en",
            "audio_ms": 0,
            "latency_ms": 0,
            "avg_logprob": None,
            "no_speech_prob": None,
            "start_ms": 0,
            "end_ms": 0,
        },
        "SpeechEnd": {"type": "speech_end", "utterance_id": "u1", "start_ms": 0, "end_ms": 0},
    }[name]


@pytest.mark.parametrize("name", ["Ready", "Final", "SpeechEnd"])
def test_edge_values_are_allowed(name: str, server_event_validator: Draft202012Validator) -> None:
    server_event_validator.validate(contract_example(name))


def test_the_schema_rejects_what_the_main_app_must_not_rely_on(server_event_validator: Draft202012Validator) -> None:
    bad = [
        {"type": "partial", "utterance_id": "u1", "text": ""},  # partials are never empty
        {"type": "speech_start", "utterance_id": "x1", "at_ms": 0},
        {"type": "final", "utterance_id": "u1", "text": "hi"},  # missing fields
        {"type": "speech_end", "utterance_id": "u1", "start_ms": 0},  # no end
        {"type": "speech_end", "utterance_id": "u1", "start_ms": -32, "end_ms": 0},  # before the stream began
        {"type": "error", "code": "oops", "message": "?"},
        {"type": "ready", "session_id": "a", "model": "m", "device": "cpu", "language": "en", "sample_rate": 1, "x": 1},
    ]
    for event in bad:
        assert not server_event_validator.is_valid(event), event
