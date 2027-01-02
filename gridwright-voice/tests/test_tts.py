"""The voice: how a text is cut into phrases, how it is made ready, and ``POST /v1/audio/speech``."""

from __future__ import annotations

import asyncio
import io
import json
import threading
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from gridwright_voice.api import create_app
from gridwright_voice.audio import resample_clip
from gridwright_voice.errors import EngineUnavailable, SpeechFailed
from gridwright_voice.hub import HUB_MODELS, SMART_TURN, SUPERTONIC, download, find_or_download, locate
from gridwright_voice.stt import FakeStt
from gridwright_voice.tts import (
    KEPT,
    PHRASE_MAX,
    SPEECH_RATE,
    FakeTts,
    SpeechOptions,
    SupertonicTts,
    TtsRunner,
    language_of,
    phrases,
)
from gridwright_voice.vad import EnergyVad
from synth import make_settings

SAY = SpeechOptions("A1")


# ---------------------------------------------------------------------- the text
@pytest.mark.parametrize(
    ("text", "spoken"),
    [
        ("Zoomed in.", ["Zoomed in."]),
        ("Added two 250 k V A transformers.", ["Added two 250 k V A transformers."]),
        ("Done. S 4 has 2.5 kilometres.", ["Done. S 4 has 2.5 kilometres."]),  # short ones in one breath
        (
            "The feeder has twelve transformers in all. Two of the switches are open.",
            ["The feeder has twelve transformers in all.", "Two of the switches are open."],
        ),
        (
            "The first line of the answer is here\n\nand the second",
            ["The first line of the answer is here", "and the second"],
        ),
        (" \n ... \n", []),
        ("", []),
    ],
)
def test_a_text_is_spoken_phrase_by_phrase(text: str, spoken: list[str]) -> None:
    assert phrases(text) == spoken


def test_a_long_sentence_is_cut_at_a_comma_or_a_space() -> None:
    listed = "The feeder has " + ", ".join(f"transformer {i}" for i in range(60)) + "."
    cut = phrases(listed)
    assert all(len(p) <= PHRASE_MAX for p in cut)
    assert " ".join(cut) == listed
    assert all(p.endswith((",", ".")) for p in cut)
    assert all(len(p) <= PHRASE_MAX for p in phrases("word " * 200))
    assert "".join(phrases("x" * 700)) == "x" * 700


@pytest.mark.parametrize(
    ("text", "first"),
    [
        ("Added T R 2, 250 k V A, at S 3, the feeder's usual size.", "Added T R 2,"),
        ("Load flow done: 2 lines are above 80 percent of their rating.", "Load flow done:"),
        ("Added T R 2, 250 k V A, at S 3.", None),  # short
        ("S 7, the longest line of this feeder, has 840 metres of cable.", "S 7, the longest line of this feeder,"),
        ("The transformer at the end of the longest line of this feeder, T R 7, is open.", None),  # too late to help
        ("The feeder has 3,150 k V A and 12 transformers on it at present.", None),
    ],
)
def test_a_long_sentence_is_begun_at_its_first_comma(text: str, first: str | None) -> None:
    assert phrases(text) == ([text] if first is None else [first, text[len(first) + 1 :]])


def test_the_language_follows_the_script() -> None:
    assert (language_of("Added a line"), language_of("एक लाइन जोड़ी")) == ("en", "hi")


def test_resampling_keeps_the_sound_and_the_length() -> None:
    t = np.arange(44_100) / 44_100
    got = resample_clip(np.sin(2 * np.pi * 1000 * t).astype(np.float32), 44_100, 24_000)
    want = np.sin(2 * np.pi * 1000 * np.arange(24_000) / 24_000)
    assert got.dtype == np.float32
    assert len(got) == 24_000
    assert np.abs(got - want).max() < 1e-3
    high = resample_clip(np.sin(2 * np.pi * 15_000 * t).astype(np.float32), 44_100, 24_000)
    assert np.abs(high).max() < 1e-3  # what the lower rate cannot hold is gone, not folded back


# ---------------------------------------------------------------------- the engine, without its models
def supertonic(folder: Path) -> tuple[SupertonicTts, list[tuple[str, dict[str, np.ndarray]]]]:
    """Supertonic with stubs for its four models, which note what they get: 0.5 s of speech for any text."""
    ran: list[tuple[str, dict[str, np.ndarray]]] = []

    class Stub:
        def __init__(self, part: str) -> None:
            self.part = part

        def run(self, _: None, inputs: dict[str, np.ndarray]) -> list[np.ndarray]:
            ran.append((self.part, inputs))
            if self.part == "duration_predictor":
                return [np.array([0.5], dtype=np.float32)]
            if self.part == "text_encoder":
                return [np.zeros((1, 4, inputs["text_ids"].shape[1]), dtype=np.float32)]
            if self.part == "vector_estimator":
                return [inputs["noisy_latent"] * 0.5]
            return [np.ones((1, inputs["latent"].shape[2] * 3072), dtype=np.float32) * 0.1]

    styles = folder / "voice_styles"
    styles.mkdir()
    for voice in ("F1", "M1"):
        tensor = {"data": [1.0] * 6, "dims": [1, 2, 3]}
        (styles / f"{voice}.json").write_text(json.dumps({"style_ttl": tensor, "style_dp": tensor}), encoding="utf-8")
    engine = SupertonicTts(folder, steps=3, threads=1)
    engine._folder = folder
    engine._sessions = {p: Stub(p) for p in ("duration_predictor", "text_encoder", "vector_estimator", "vocoder")}
    # the characters the model knows, by code point; -1: not in its table
    engine._indexer = [
        i if chr(i) in "<>/.,'\" abcdefghijklmnopqrstuvwxyzABT0123456789-é" else -1 for i in range(0x300)
    ]
    engine._rate, engine._chunk, engine._width = 44_100, 3072, 144
    return engine, ran


def test_the_model_runs_its_steps_and_gives_the_length_it_predicted(tmp_path: Path) -> None:
    engine, ran = supertonic(tmp_path)
    audio = engine.speak("Added a line", SpeechOptions("F1", speed=1.25))
    assert len(audio) == round(SPEECH_RATE * 0.5 / 1.25)
    assert audio.dtype == np.float32
    assert [part for part, _ in ran] == [
        "duration_predictor",
        "text_encoder",
        *["vector_estimator"] * 3,
        "vocoder",
    ]
    steps = [i for part, i in ran if part == "vector_estimator"]
    assert [float(i["current_step"][0]) for i in steps] == [0, 1, 2]
    assert {float(i["total_step"][0]) for i in steps} == {3}
    assert steps[0]["noisy_latent"].shape == (1, 144, 6)  # 0.4 s at 44.1 kHz in chunks of 3072


@pytest.mark.parametrize(
    ("phrase", "language", "read"),
    [
        ("Added a line", "en", "<en>Added a line.</en>"),
        ("two \u2013 three", "en", "<en>two - three.</en>"),
        ("“TB” [a/b]", "en", '<en>"TB" a b.</en>'),
        ("café #4 ⚡", "en", "<en>cafe 4.</en>"),  # the accent stands alone after decomposition, unknown here
        ("a line", "xx", "<na>a line.</na>"),
        ("is it ,", "en", "<en>is it,</en>"),
    ],
)
def test_how_the_model_reads_a_text(tmp_path: Path, phrase: str, language: str, read: str) -> None:
    engine, _ = supertonic(tmp_path)
    assert "".join(chr(i) for i in engine._ids(phrase, language)[0]) == read


def test_an_unknown_voice_is_an_error(tmp_path: Path) -> None:
    engine, _ = supertonic(tmp_path)
    with pytest.raises(EngineUnavailable, match="alloy"):
        engine.speak("Added a line", SpeechOptions("alloy"))


# ---------------------------------------------------------------------- the files
class FakeHub:
    """``snapshot_download``: offline calls see what is under ``root``, others put the asked files there."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[dict[str, Any]] = []

    def __call__(self, repo: str, **asked: Any) -> str:
        self.calls.append({"repo": repo, **asked})
        folder = self.root / repo.replace("/", "--") / asked["revision"]
        if asked.get("local_files_only"):
            # the real one misses the rest of the repository unless it is told which files are wanted
            if not folder.is_dir() or "allow_patterns" not in asked:
                raise FileNotFoundError(repo)
        else:
            for name in asked["allow_patterns"]:
                (folder / name).parent.mkdir(parents=True, exist_ok=True)
                (folder / name).write_bytes(b"x")
        return str(folder)


def test_model_files_are_fetched_once_and_pinned(tmp_path: Path) -> None:
    hub = FakeHub(tmp_path)
    assert locate(SUPERTONIC, tmp_path, hub) is None
    folder = find_or_download(SUPERTONIC, tmp_path, hub)
    assert find_or_download(SUPERTONIC, tmp_path, hub) == folder == locate(SUPERTONIC, tmp_path, hub)
    online = [c for c in hub.calls if not c.get("local_files_only")]
    assert [c["revision"] for c in online] == [SUPERTONIC.revision]
    assert all(len(m.revision) == 40 for m in HUB_MODELS.values())


def test_a_download_that_stopped_half_way_is_not_taken_for_whole(tmp_path: Path) -> None:
    hub = FakeHub(tmp_path)
    folder = download(SMART_TURN, tmp_path, hub)
    (folder / SMART_TURN.files[0]).unlink()
    assert locate(SMART_TURN, tmp_path, hub) is None


# ---------------------------------------------------------------------- the runner
async def heard(runner: TtsRunner, text: str) -> list[np.ndarray]:
    return [part async for part in runner.speak(text, SAY)]


async def test_the_voice_is_loaded_when_it_is_first_asked_for() -> None:
    engine = FakeTts(loaded=False)
    runner = TtsRunner(engine, workers=0)
    assert runner.state == "idle"
    parts = await heard(runner, "The feeder has twelve transformers in all. Two of the switches are open.")
    assert runner.state == "ready"
    assert [phrase for phrase, _ in engine.said] == [
        "The feeder has twelve transformers in all.",
        "Two of the switches are open.",
    ]
    assert not parts[1][: int(0.1 * SPEECH_RATE)].any()  # a breath between two sentences


async def test_what_is_said_again_and_again_is_made_once() -> None:
    engine = FakeTts()
    runner = TtsRunner(engine, workers=0)
    long = "This sentence is so long that it will hardly be said a second time as it is."
    for _ in range(2):
        first = await heard(runner, "One moment.")
        await heard(runner, long)
    assert [phrase for phrase, _ in engine.said] == ["One moment.", long, long]
    assert first[0].any()
    async for _ in runner.speak("One moment.", SpeechOptions("B2")):
        pass
    assert engine.said[-1] == ("One moment.", SpeechOptions("B2"))  # another voice
    for i in range(KEPT):
        await heard(runner, f"Added S {i}.")
    await heard(runner, "One moment.")
    assert engine.said[-1][0] == "One moment."  # the oldest were forgotten


async def test_nobody_waits_for_the_download() -> None:
    go = threading.Event()

    class Slow(FakeTts):
        def load(self) -> None:
            go.wait(5)
            super().load()

    runner = TtsRunner(Slow(loaded=False, on_disk=False))
    try:
        assert runner.state == "missing"
        for _ in range(2):  # the second request does not start another one
            with pytest.raises(EngineUnavailable, match="downloaded"):
                await runner.ready()
        assert runner.state == "downloading"
        go.set()
        assert runner._getting is not None
        await asyncio.wait_for(runner._getting, 5)
        assert runner.state == "ready"
        assert await heard(runner, "Done.")
    finally:
        go.set()
        runner.shutdown()


async def test_a_download_that_fails_is_tried_again_with_the_next_request() -> None:
    engine = FakeTts(loaded=False, on_disk=False, fail=True)
    runner = TtsRunner(engine, workers=0)
    with pytest.raises(EngineUnavailable):
        await runner.ready()
    await asyncio.sleep(0)
    assert (runner.state, runner.error) == ("failed", "no such file")
    engine.fail = False
    with pytest.raises(EngineUnavailable, match="downloaded"):
        await runner.ready()
    await asyncio.sleep(0)
    assert (runner.state, runner.error) == ("ready", None)


async def test_an_engine_that_breaks_is_reported() -> None:
    class Broken(FakeTts):
        def speak(self, phrase: str, options: SpeechOptions) -> np.ndarray:
            raise RuntimeError("bad shape")

    with pytest.raises(SpeechFailed, match="bad shape"):
        await heard(TtsRunner(Broken(), workers=0), "Done.")


async def test_no_voice_when_it_is_switched_off() -> None:
    runner = TtsRunner(None)
    assert runner.state == "off"
    with pytest.raises(EngineUnavailable, match="switched off"):
        await runner.ready()


# ---------------------------------------------------------------------- the API
def client(tts: FakeTts | None, **settings: Any) -> TestClient:
    return TestClient(create_app(make_settings(**settings), stt=FakeStt(), vad_factory=EnergyVad, tts=tts))


def test_speech_as_a_file_and_as_samples() -> None:
    engine = FakeTts()
    text = "The feeder has twelve transformers in all. Two of the switches are open."
    with client(engine) as c:
        file = c.post("/v1/audio/speech", json={"input": text})
        raw = c.post("/v1/audio/speech", json={"input": text, "response_format": "pcm", "voice": "B2", "speed": 2})
    assert (file.status_code, file.headers["content-type"]) == (200, "audio/wav")
    with wave.open(io.BytesIO(file.content)) as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, SPEECH_RATE)
        length = wav.getnframes()
    assert raw.headers["content-type"] == "audio/pcm"
    assert raw.headers["x-sample-rate"] == str(SPEECH_RATE)
    assert len(raw.content) < length * 2 < 2 * len(raw.content)  # twice as fast, with the same pause in it
    assert {(o.voice, o.speed, o.language) for _, o in engine.said} == {("A1", 1.05, "en"), ("B2", 2.0, "en")}


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"input": ""},
        {"input": "..."},
        {"input": "x" * 5000},
        {"input": "Done", "voice": "alloy"},
        {"input": "Done", "response_format": "mp3"},
        {"input": "Done", "speed": 9},
    ],
)
def test_speech_rejects_what_it_cannot_do(body: dict[str, Any], error_body_validator: Draft202012Validator) -> None:
    with client(FakeTts()) as c:
        answer = c.post("/v1/audio/speech", json=body)
    assert answer.status_code == 422
    error_body_validator.validate(answer.json())
    assert answer.json()["error"] == "invalid_request"


def test_speech_needs_the_key() -> None:
    with client(FakeTts(), api_key="secret") as c:
        assert c.post("/v1/audio/speech", json={"input": "Done"}).status_code == 401
        assert c.post("/v1/audio/speech", json={"input": "Done"}, headers={"X-API-Key": "secret"}).status_code == 200


def test_without_a_voice_the_client_is_told(error_body_validator: Draft202012Validator) -> None:
    with client(None) as c:
        answer = c.post("/v1/audio/speech", json={"input": "Done"})
        assert c.get("/health").json()["voice"] == {"model": None, "state": "off", "name": None, "error": None}
    assert (answer.status_code, answer.json()["error"]) == (503, "engine_unavailable")
    error_body_validator.validate(answer.json())


def test_health_and_the_model_list_tell_of_the_voice() -> None:
    with client(FakeTts(loaded=False)) as c:
        assert c.get("/health").json()["voice"] == {
            "model": "fake-voice",
            "state": "idle",
            "name": "F3",
            "error": None,
        }
        c.post("/v1/audio/speech", json={"input": "Done"})
        assert c.get("/health").json()["voice"]["state"] == "ready"
        assert c.get("/health").json()["turn_detection"] is None
        listed = {m["id"]: m for m in c.get("/v1/models").json()["data"]}
    assert {SMART_TURN.name, SUPERTONIC.name} <= set(listed)
    assert listed[SUPERTONIC.name]["active"] is False
