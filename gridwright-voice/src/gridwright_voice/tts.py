"""Text to speech: an engine behind a small Protocol, and the runner that gets it ready and keeps it off the event loop.

``SupertonicTts`` is the real engine (four ONNX models on onnxruntime, which the ``stt`` extra already brings);
``FakeTts`` gives the tests a tone per sentence. What to say, and how a unit or a name is read aloud, is the client's
business: this service speaks the text it gets.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

import numpy as np

from gridwright_voice.audio import resample_clip
from gridwright_voice.errors import EngineUnavailable, SpeechFailed, VoiceError
from gridwright_voice.hub import SUPERTONIC, VOICES, find_or_download, locate
from gridwright_voice.logging import get_logger

log = get_logger("gridwright_voice.tts")

SPEECH_RATE = 24_000  # of what the API gives out: OpenAI's rate for ``pcm``
PAUSE_S = 0.15  # between two sentences
PHRASE_MIN = 30  # characters; shorter sentences are spoken in one breath with the next
PHRASE_MAX = 280  # the engine gets unclear on longer ones
FIRST_CUT = re.compile(r"(?<=[,:;]) ")  # where the first piece of a long sentence may end
FIRST_MIN, FIRST_MAX = 8, 45  # characters of that piece; a sentence that is no longer than this stays whole
KEPT_MAX = 60  # characters: a short phrase is said again and again ("One moment."), so its sound is kept
KEPT = 64  # of these, some 10 MB
# Of Supertonic 3, by ISO code; "na" is its own code for any other.
LANGUAGES = "ar bg cs da de el en es et fi fr hi hr hu id it ja ko lt lv nl pl pt ro ru sk sl sv tr uk vi"
_SENTENCE_END = re.compile(r"(?<=[.!?…।])[\"')\]]*\s+|\n+")
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")


@dataclass(frozen=True)
class SpeechOptions:
    voice: str
    speed: float = 1.0
    language: str = "en"


@runtime_checkable
class TextToSpeech(Protocol):
    """A blocking engine. ``TtsRunner`` calls it on its thread."""

    @property
    def name(self) -> str: ...

    @property
    def voices(self) -> tuple[str, ...]: ...

    @property
    def loaded(self) -> bool: ...

    def available(self) -> bool:
        """Whether its files are on disk, so that loading takes seconds and not a download."""
        ...

    def load(self) -> None: ...

    def speak(self, phrase: str, options: SpeechOptions) -> np.ndarray:
        """Mono float32 at ``SPEECH_RATE``."""
        ...


def language_of(text: str) -> str:
    """For a request that names no language: Hindi when it is written in Devanagari, else English."""
    return "hi" if _DEVANAGARI.search(text) else "en"


def phrases(text: str) -> list[str]:
    """The text in the pieces it is spoken in: sentence by sentence, so that the first can be heard while the next is
    made. Very short ones stay with their neighbour, very long ones are cut at a comma or a space. A long sentence that
    comes first is begun at its first comma: it is as clear, and heard in half the time (docs/models.md, section 8)."""
    out: list[str] = []
    for sentence in (" ".join(s.split()) for s in _SENTENCE_END.split(text)):
        if not re.search(r"\w", sentence):
            continue
        if out and len(out[-1]) < PHRASE_MIN:
            out[-1] = f"{out[-1]} {sentence}"
        else:
            out.append(sentence)
        while len(out[-1]) > PHRASE_MAX:
            piece = out.pop()
            cut = max(piece.rfind(mark, PHRASE_MAX // 2, PHRASE_MAX) for mark in (", ", "; ", ": "))
            cut = cut + 1 if cut > 0 else max(piece.rfind(" ", 1, PHRASE_MAX), 0) or PHRASE_MAX
            out += [piece[:cut].strip(), piece[cut:].strip()]
    if out and len(out[0]) > FIRST_MAX and (comma := FIRST_CUT.search(out[0], FIRST_MIN, FIRST_MAX + 1)):
        out[:1] = [out[0][: comma.start()], out[0][comma.end() :]]
    return out


class SupertonicTts:
    """Supertonic 3 (Supertone): a flow-matching model in 31 languages, several times faster than real time on a laptop
    CPU where Kokoro is not (docs/models.md, section 8). More ``steps`` make it clearer and slower."""

    name = SUPERTONIC.name
    voices = VOICES

    # Characters the model does not know, as ones it does.
    _PLAIN = str.maketrans(
        dict.fromkeys("\u2010\u2011\u2013\u2014", "-")
        | dict.fromkeys("\u201c\u201d", '"')
        | dict.fromkeys("\u2018\u2019`", "'")
        | dict.fromkeys("_[]|/#\u2192\u2190\\", " ")
        | {"@": " at "}
    )

    def __init__(self, models_dir: Path, *, steps: int, threads: int) -> None:
        self._models_dir = models_dir
        self._steps = steps
        self._threads = threads
        self._lock = threading.Lock()
        self._folder: Path | None = None
        self._sessions: dict[str, Any] | None = None
        self._styles: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        self._noise = np.random.default_rng()

    @property
    def loaded(self) -> bool:
        return self._sessions is not None

    def available(self) -> bool:
        return self.loaded or locate(SUPERTONIC, self._models_dir) is not None

    def load(self) -> None:
        with self._lock:
            if self._sessions is not None:
                return
            started = time.perf_counter()
            try:
                import onnxruntime
            except ImportError as exc:
                raise EngineUnavailable("The voice needs onnxruntime (the 'stt' extra)") from exc
            try:
                folder = find_or_download(SUPERTONIC, self._models_dir)
                options = onnxruntime.SessionOptions()
                options.intra_op_num_threads = self._threads
                options.inter_op_num_threads = 1
                options.log_severity_level = 4
                sessions = {
                    part: onnxruntime.InferenceSession(
                        str(folder / "onnx" / f"{part}.onnx"), sess_options=options, providers=["CPUExecutionProvider"]
                    )
                    for part in ("duration_predictor", "text_encoder", "vector_estimator", "vocoder")
                }
                config = json.loads((folder / "onnx" / "tts.json").read_text(encoding="utf-8"))
                self._indexer = json.loads((folder / "onnx" / "unicode_indexer.json").read_text(encoding="utf-8"))
                self._rate = int(config["ae"]["sample_rate"])
                self._chunk = int(config["ae"]["base_chunk_size"]) * int(config["ttl"]["chunk_compress_factor"])
                self._width = int(config["ttl"]["latent_dim"]) * int(config["ttl"]["chunk_compress_factor"])
            except Exception as exc:  # the hub, the network, a damaged file
                raise EngineUnavailable(f"Could not load the voice {self.name}: {exc}") from exc
            self._folder, self._sessions = folder, sessions
            log.info("voice_loaded", model=self.name, seconds=round(time.perf_counter() - started, 2))

    def speak(self, phrase: str, options: SpeechOptions) -> np.ndarray:
        self.load()
        run = self._run
        style, rhythm = self._style(options.voice)
        ids = self._ids(phrase, options.language)
        mask = np.ones((1, 1, ids.shape[1]), dtype=np.float32)
        seconds = float(run("duration_predictor", text_ids=ids, style_dp=rhythm, text_mask=mask)[0]) / options.speed
        meaning = run("text_encoder", text_ids=ids, style_ttl=style, text_mask=mask)
        samples = max(1, int(seconds * self._rate))
        length = -(-samples // self._chunk)
        latent = self._noise.standard_normal((1, self._width, length)).astype(np.float32)
        for step in range(self._steps):
            latent = run(
                "vector_estimator",
                noisy_latent=latent,
                text_emb=meaning,
                style_ttl=style,
                text_mask=mask,
                latent_mask=np.ones((1, 1, length), dtype=np.float32),
                current_step=np.array([step], dtype=np.float32),
                total_step=np.array([self._steps], dtype=np.float32),
            )
        audio = np.asarray(run("vocoder", latent=latent)).reshape(-1)[:samples]
        return resample_clip(audio, self._rate, SPEECH_RATE)

    def _run(self, part: str, **inputs: np.ndarray) -> np.ndarray:
        if self._sessions is None:
            raise EngineUnavailable("The voice is not loaded")
        return np.asarray(self._sessions[part].run(None, inputs)[0])

    def _style(self, voice: str) -> tuple[np.ndarray, np.ndarray]:
        """What makes the voice: how it sounds, and its rhythm."""
        if voice not in self._styles:
            if self._folder is None or voice not in self.voices:
                raise EngineUnavailable(f"There is no voice {voice!r}")
            stored = json.loads((self._folder / "voice_styles" / f"{voice}.json").read_text(encoding="utf-8"))
            sound, rhythm = (
                np.array(stored[key]["data"], dtype=np.float32).reshape(stored[key]["dims"])
                for key in ("style_ttl", "style_dp")
            )
            self._styles[voice] = (sound, rhythm)
        return self._styles[voice]

    def _ids(self, phrase: str, language: str) -> np.ndarray:
        """The text as the model reads it: decomposed characters between language marks, each as its number in the
        model's table. Characters it has none for are left out."""
        table = self._indexer
        text = unicodedata.normalize("NFKD", phrase).translate(self._PLAIN)
        text = " ".join("".join(c for c in text if ord(c) < len(table) and table[ord(c)] >= 0).split())
        text = re.sub(r" (?=[,.!?;:'])", "", text)
        if not re.search(r"[.!?;:,'\")…।]$", text):
            text += "."
        code = language if language in LANGUAGES.split() else "na"
        return np.array([[table[ord(c)] for c in f"<{code}>{text}</{code}>"]], dtype=np.int64)


@dataclass
class FakeTts:
    """A tone for each phrase, as long as its text: 10 ms per character."""

    loaded: bool = True
    on_disk: bool = True
    fail: bool = False
    said: list[tuple[str, SpeechOptions]] = field(default_factory=list)
    name: str = "fake-voice"
    voices: tuple[str, ...] = ("A1", "B2")

    def available(self) -> bool:
        return self.loaded or self.on_disk

    def load(self) -> None:
        if self.fail:
            raise EngineUnavailable("no such file")
        self.loaded = self.on_disk = True

    def speak(self, phrase: str, options: SpeechOptions) -> np.ndarray:
        self.load()
        self.said.append((phrase, options))
        n = int(SPEECH_RATE * 0.01 * len(phrase) / options.speed)
        return (0.2 * np.sin(2 * np.pi * 220 * np.arange(n) / SPEECH_RATE)).astype(np.float32)


VoiceState = Literal["off", "missing", "downloading", "idle", "loading", "ready", "failed"]


class TtsRunner:
    """The voice on a thread of its own, loaded when it is first asked for: a user who never has the replies read aloud
    does not pay its memory. A download takes minutes, so nobody waits for it: until it is done there is no voice."""

    def __init__(self, engine: TextToSpeech | None, workers: int = 1) -> None:
        self.engine = engine
        self._pool = (
            ThreadPoolExecutor(max_workers=workers, thread_name_prefix="gridwright_voice-tts") if workers else None
        )
        self._kept: OrderedDict[tuple[str, SpeechOptions], np.ndarray] = OrderedDict()  # the one used last at the end
        self._getting: asyncio.Task[None] | None = None  # the download
        self._loading = False
        self.error: str | None = None

    @property
    def state(self) -> VoiceState:
        if self.engine is None:
            return "off"
        if self.engine.loaded:
            return "ready"
        if self._getting is not None and not self._getting.done():
            return "downloading"
        if self._loading:
            return "loading"
        if self.error is not None:
            return "failed"
        return "idle" if self.engine.available() else "missing"

    async def ready(self) -> TextToSpeech:
        """The loaded engine. Raises when there is none, or when its files are still on their way."""
        engine = self.engine
        if engine is None:
            raise EngineUnavailable("The voice is switched off (GRIDWRIGHT_VOICE_TTS)")
        if engine.loaded:
            return engine
        if self._getting is None or self._getting.done():
            if await asyncio.to_thread(engine.available):
                await self._load(engine)
                return engine
            self._getting = asyncio.create_task(self._get(engine))
        raise EngineUnavailable("The voice is being downloaded")

    async def _load(self, engine: TextToSpeech) -> None:
        self._loading = True
        try:
            await self._call(engine.load)
            self.error = None
        except VoiceError as exc:
            self.error = exc.message
            log.warning("voice_load_failed", error=exc.message)
            raise
        finally:
            self._loading = False

    async def _get(self, engine: TextToSpeech) -> None:
        with_error: str | None = None
        try:
            await self._call(engine.load)
        except VoiceError as exc:
            with_error = exc.message
            log.warning("voice_download_failed", error=with_error)
        self.error = with_error

    async def speak(self, text: str, options: SpeechOptions) -> AsyncIterator[np.ndarray]:
        """The text phrase by phrase, each as soon as it is made."""
        engine = await self.ready()
        before = ""
        for phrase in phrases(text):
            audio = await self._phrase(engine, phrase, options)
            pause = PAUSE_S if before.endswith((".", "!", "?", "…", "।")) else 0.0
            yield np.concatenate([np.zeros(int(pause * SPEECH_RATE), dtype=np.float32), audio]) if pause else audio
            before = phrase

    async def _phrase(self, engine: TextToSpeech, phrase: str, options: SpeechOptions) -> np.ndarray:
        kept = self._kept.pop((phrase, options), None)
        if kept is not None:
            self._kept[phrase, options] = kept
            return kept
        started = time.perf_counter()
        try:
            audio: np.ndarray = await self._call(engine.speak, phrase, options)
        except VoiceError:
            raise
        except Exception as exc:
            raise SpeechFailed(f"The text could not be spoken: {exc}") from exc
        log.info(
            "spoken",
            chars=len(phrase),
            audio_ms=round(len(audio) * 1000 / SPEECH_RATE),
            ms=round((time.perf_counter() - started) * 1000),
        )
        if len(phrase) <= KEPT_MAX:
            self._kept[phrase, options] = audio
            if len(self._kept) > KEPT:
                self._kept.popitem(last=False)
        return audio

    async def _call(self, call: Any, *args: Any) -> Any:
        if self._pool is None:
            return call(*args)
        return await asyncio.get_running_loop().run_in_executor(self._pool, call, *args)

    def shutdown(self) -> None:
        if self._getting is not None:
            self._getting.cancel()
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
