"""Speech-to-text engines behind one small Protocol, and the executor that keeps them off the event loop.

``FasterWhisperStt`` is the real engine (CTranslate2). ``FakeStt`` returns scripted text instantly, so the segmenter,
the stream and the HTTP API are tested without a model, a GPU or the network.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

import numpy as np

from gridwright_voice.config import ModelChoice, Settings, resolve_model, whisper_language
from gridwright_voice.errors import EngineUnavailable, TranscriptionFailed
from gridwright_voice.logging import get_logger

log = get_logger("gridwright_voice.stt")

SAMPLE_RATE = 16000
MAX_HOTWORDS = 64
MAX_PROMPT_CHARS = 1000

# Names faster-whisper resolves to Hugging Face repos; used when faster-whisper is not installed.
KNOWN_MODELS = (
    "tiny",
    "tiny.en",
    "base",
    "base.en",
    "small",
    "small.en",
    "medium",
    "medium.en",
    "large-v3",
    "large-v3-turbo",
    "distil-large-v3",
)


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    text: str
    avg_logprob: float
    no_speech_prob: float
    compression_ratio: float = 0.0


@dataclass(frozen=True)
class Transcription:
    """One utterance or file, as text plus the confidence numbers the main app can gate on."""

    text: str
    language: str
    duration_s: float
    segments: tuple[Segment, ...] = ()
    inference_ms: float = 0.0

    @property
    def avg_logprob(self) -> float | None:
        """Duration-weighted mean over segments; ``None`` when nothing was recognised."""
        if not self.segments:
            return None
        weights = np.array([max(s.end - s.start, 0.01) for s in self.segments])
        values = np.array([s.avg_logprob for s in self.segments])
        return round(float(np.average(values, weights=weights)), 4)

    @property
    def no_speech_prob(self) -> float | None:
        if not self.segments:
            return None
        return round(max(s.no_speech_prob for s in self.segments), 4)


@dataclass(frozen=True)
class TranscribeOptions:
    language: str | None = None  # Whisper code, None = detect
    prompt: str | None = None
    hotwords: tuple[str, ...] = ()
    beam_size: int = 1
    fast: bool = False  # partials: greedy, no temperature fallback


@runtime_checkable
class SpeechToText(Protocol):
    """A blocking engine. ``SttRunner`` calls it on a worker thread."""

    @property
    def model_name(self) -> str: ...

    @property
    def device(self) -> str: ...

    @property
    def compute_type(self) -> str: ...

    @property
    def loaded(self) -> bool: ...

    def load(self) -> None: ...

    def transcribe(self, audio: np.ndarray, options: TranscribeOptions) -> Transcription: ...


def cuda_device_count() -> int:
    try:
        import ctranslate2
    except ImportError:
        return 0
    try:
        return int(ctranslate2.get_cuda_device_count())
    except Exception:  # a broken CUDA install raises here; treat it as no GPU
        return 0


def cpu_threads(setting: int) -> int:
    """``0`` means up to 8 threads: CTranslate2's own default of 4 was 30 % slower on a 12-thread laptop CPU."""
    return setting if setting > 0 else min(8, os.cpu_count() or 4)


def faster_whisper_installed() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


def available_models() -> list[str]:
    try:
        from faster_whisper.utils import available_models as fw_models
    except ImportError:
        return list(KNOWN_MODELS)
    return list(fw_models())


def _hf_env() -> None:
    """No telemetry with model downloads; nothing about the user goes out with them."""
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


# ``faster_whisper.utils.download_model`` or a test double with the same keyword arguments.
Downloader = Callable[..., Any]

# A snapshot with these files loads without any further request; a download interrupted half-way lacks one of them.
# (``preprocessor_config.json`` and ``vocabulary.*`` are optional: faster-whisper has defaults for them.)
MODEL_FILES = ("model.bin", "config.json", "tokenizer.json")


@dataclass(frozen=True)
class ModelFiles:
    """Where a model's files are and how they got there: a ``path`` given in the settings, the local ``cache``
    (no network), or a ``download`` made just now."""

    path: str
    source: Literal["path", "cache", "download"]


def _download_model() -> Downloader:
    try:
        from faster_whisper.utils import download_model
    except ImportError as exc:
        raise EngineUnavailable("Install the 'stt' extra to download models") from exc
    return download_model


def locate_model(
    name: str, models_dir: str | os.PathLike[str], download: Downloader | None = None
) -> ModelFiles | None:
    """The model's local files, or ``None`` when they are not here. Never touches the network.

    ``local_files_only=True`` makes the hub client read its cache alone; without it, every load asked huggingface.co
    for the current revision even with the files already on disk (seen live at each start), and an offline machine
    waited for that request to fail before falling back to the cache.
    """
    if os.path.isdir(name):
        return ModelFiles(name, "path")
    try:
        fetch = download or _download_model()
    except EngineUnavailable:
        return None
    _hf_env()
    try:
        path = str(fetch(name, local_files_only=True, cache_dir=str(models_dir)))
    except Exception:  # missing from the cache raises a hub-specific error
        return None
    if not all(os.path.isfile(os.path.join(path, f)) for f in MODEL_FILES):
        return None
    return ModelFiles(path, "cache")


def resolve_model_files(
    name: str, models_dir: str | os.PathLike[str], download: Downloader | None = None
) -> ModelFiles:
    """The model's files, from disk when they are there and from the hub only when they are not."""
    local = locate_model(name, models_dir, download)
    if local is not None:
        return local
    fetch = download or _download_model()
    _hf_env()
    os.makedirs(models_dir, exist_ok=True)
    log.info("model_download", model=name)
    return ModelFiles(str(fetch(name, cache_dir=str(models_dir))), "download")


def model_cached(name: str, models_dir: str | os.PathLike[str]) -> bool:
    """True when ``name`` is complete in ``models_dir`` (or is a local CTranslate2 directory)."""
    return locate_model(name, models_dir) is not None


def pull_model(name: str, models_dir: str | os.PathLike[str], download: Downloader | None = None) -> str:
    """Download ``name`` into ``models_dir`` and return its local path.

    Always asks the hub, unlike ``resolve_model_files``: ``models pull`` is how an operator fetches a model or
    completes an interrupted download, so it must contact huggingface.co even when a copy is cached.
    """
    fetch = download or _download_model()
    _hf_env()
    os.makedirs(models_dir, exist_ok=True)
    return str(fetch(name, cache_dir=str(models_dir)))


class FasterWhisperStt:
    """faster-whisper (CTranslate2). Loaded once; ``transcribe`` blocks and is called through ``SttRunner``.

    No Whisper-side VAD: the stream has already cut the utterance, and files are short commands or OpenAI-style
    uploads where the caller expects every word. ``condition_on_previous_text`` is off because each utterance is a
    separate command; carrying text over makes Whisper repeat the previous one. Decoding is greedy at temperature 0
    with no fallback: the fallback re-decodes low-confidence audio up to three more times (measured: 2.2 s became
    4.5 s for one command on CPU), and the main app judges confidence from ``avg_logprob`` / ``no_speech_prob``.
    """

    def __init__(self, settings: Settings, choice: ModelChoice | None = None) -> None:
        self._settings = settings
        self._choice = choice or resolve_model(settings, cuda_device_count())
        self._model: Any = None
        self._lock = threading.Lock()
        self.load_seconds: float | None = None
        self.model_files: ModelFiles | None = None

    @property
    def model_name(self) -> str:
        return self._choice.model

    @property
    def device(self) -> str:
        return self._choice.device

    @property
    def compute_type(self) -> str:
        return self._choice.compute_type

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise EngineUnavailable("faster-whisper is not installed (install the 'stt' extra)") from exc
            t0 = time.perf_counter()
            try:
                # Resolved here, cache first, and handed over as a directory: WhisperModel's own lookup asks the
                # hub for the revision on every start, even with the files on disk.
                files = resolve_model_files(self._choice.model, self._settings.models_dir)
                self._model = WhisperModel(
                    files.path,
                    device=self._choice.device,
                    compute_type=self._choice.compute_type,
                    cpu_threads=cpu_threads(self._settings.cpu_threads),
                    num_workers=self._settings.stt_workers,
                )
            except Exception as exc:  # download, CUDA and format errors all end here
                raise EngineUnavailable(f"Could not load model {self._choice.model!r}: {exc}") from exc
            self.model_files = files
            self.load_seconds = time.perf_counter() - t0
            log.info(
                "model_loaded",
                model=self._choice.model,
                device=self._choice.device,
                compute_type=self._choice.compute_type,
                source=files.source,
                seconds=round(self.load_seconds, 2),
            )

    def transcribe(self, audio: np.ndarray, options: TranscribeOptions) -> Transcription:
        self.load()
        duration = len(audio) / SAMPLE_RATE
        if len(audio) == 0:
            return Transcription(text="", language=options.language or "", duration_s=0.0)
        hotwords = ", ".join(options.hotwords[:MAX_HOTWORDS]) or None
        t0 = time.perf_counter()
        try:
            segments, info = self._model.transcribe(
                audio,
                language=options.language,
                beam_size=1 if options.fast else options.beam_size,
                temperature=0.0,
                initial_prompt=(options.prompt or None),
                hotwords=hotwords,
                condition_on_previous_text=False,
                without_timestamps=True,
                vad_filter=False,
            )
            segs = tuple(
                Segment(
                    start=round(float(s.start), 3),
                    end=round(float(s.end), 3),
                    text=s.text,
                    avg_logprob=float(s.avg_logprob),
                    no_speech_prob=float(s.no_speech_prob),
                    compression_ratio=float(s.compression_ratio),
                )
                for s in segments  # a generator: decoding happens while iterating
            )
        except Exception as exc:
            raise TranscriptionFailed(f"Transcription failed: {exc}") from exc
        text = " ".join(s.text.strip() for s in segs if s.text.strip())
        return Transcription(
            text=text,
            language=str(info.language),
            duration_s=round(duration, 3),
            segments=segs,
            inference_ms=round((time.perf_counter() - t0) * 1000, 1),
        )


@dataclass
class FakeCall:
    samples: int
    options: TranscribeOptions


@dataclass
class FakeStt:
    """Scripted engine for tests: ``text`` (a string, a list consumed in order, or a function of the audio)."""

    text: str | Sequence[str] | Callable[[np.ndarray], str] = "switch to schematic"
    language: str = "en"
    delay_s: float = 0.0
    fail: bool = False
    calls: list[FakeCall] = field(default_factory=list)
    _index: int = 0

    @property
    def model_name(self) -> str:
        return "fake"

    @property
    def device(self) -> str:
        return "cpu"

    @property
    def compute_type(self) -> str:
        return "none"

    @property
    def loaded(self) -> bool:
        return True

    def load(self) -> None:
        return None

    def transcribe(self, audio: np.ndarray, options: TranscribeOptions) -> Transcription:
        self.calls.append(FakeCall(samples=len(audio), options=options))
        if self.delay_s:
            time.sleep(self.delay_s)
        if self.fail:
            raise TranscriptionFailed("fake failure")
        if callable(self.text):
            text = self.text(audio)
        elif isinstance(self.text, str):
            text = self.text
        else:
            text = self.text[min(self._index, len(self.text) - 1)] if self.text else ""
            self._index += 1
        duration = len(audio) / SAMPLE_RATE
        segs = (Segment(0.0, round(duration, 3), text, -0.2, 0.01),) if text else ()
        return Transcription(
            text=text, language=options.language or self.language, duration_s=round(duration, 3), segments=segs
        )


class SttRunner:
    """Runs blocking engine calls on a bounded thread pool so the event loop keeps reading audio.

    ``workers=0`` runs inline (tests). CTranslate2 releases the GIL while decoding, so threads are enough; the bound
    keeps a burst of streams from oversubscribing the CPU. The runner also keeps a moving average of how long one
    call takes (``recent_ms``): Whisper pads every input to 30 s, so a call costs about the same whatever its length,
    and the stream uses that number to skip partials the engine cannot keep up with (they would delay the final).
    """

    EMA_WEIGHT = 0.3

    def __init__(self, workers: int = 1) -> None:
        self._pool = (
            ThreadPoolExecutor(max_workers=workers, thread_name_prefix="gridwright_voice-stt") if workers else None
        )
        self.recent_ms: float | None = None

    def keeps_up(self, budget_ms: float) -> bool:
        """True when one call is expected to fit in ``budget_ms`` (or nothing has been measured yet)."""
        return self.recent_ms is None or self.recent_ms <= budget_ms

    def _observe(self, ms: float) -> None:
        self.recent_ms = ms if self.recent_ms is None else (1 - self.EMA_WEIGHT) * self.recent_ms + self.EMA_WEIGHT * ms

    def _timed(self, stt: SpeechToText, audio: np.ndarray, options: TranscribeOptions) -> Transcription:
        t0 = time.perf_counter()
        try:
            return stt.transcribe(audio, options)
        finally:
            self._observe((time.perf_counter() - t0) * 1000)

    async def run(self, stt: SpeechToText, audio: np.ndarray, options: TranscribeOptions) -> Transcription:
        if self._pool is None:
            return self._timed(stt, audio, options)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._pool, self._timed, stt, audio, options)

    async def load(self, stt: SpeechToText) -> None:
        if self._pool is None:
            stt.load()
            return
        await asyncio.get_running_loop().run_in_executor(self._pool, stt.load)

    async def warm_up(self, stt: SpeechToText, language: str | None = None) -> float:
        """One call on a second of silence: the first call is slower (allocations), and it seeds ``recent_ms``."""
        await self.run(stt, np.zeros(SAMPLE_RATE, dtype=np.float32), TranscribeOptions(language=language))
        return self.recent_ms or 0.0

    def shutdown(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)


def options_for(
    settings: Settings,
    language: str | None = None,
    prompt: str | None = None,
    hotwords: Sequence[str] | None = None,
    fast: bool = False,
) -> TranscribeOptions:
    """Request values over settings; the vocabulary always comes from the client."""
    return TranscribeOptions(
        language=whisper_language(language or settings.language),
        prompt=(prompt.strip()[:MAX_PROMPT_CHARS] or None) if prompt else None,
        hotwords=tuple(h.strip() for h in (hotwords or ()) if h and h.strip())[:MAX_HOTWORDS],
        beam_size=settings.beam_size,
        fast=fast,
    )
