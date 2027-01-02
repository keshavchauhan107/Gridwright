"""Whether a speaker who has just paused is done, or in the middle of a sentence.

Silence alone cannot tell "add a transformer" from "add a transformer ... with 250 kVA": a short wait cuts sentences in
two, a long one makes every answer late. ``SmartTurn`` listens to how the words ended (intonation, a trailing "and") and
says how likely it is that the speaker is done; the segmenter asks it early in each pause.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import numpy as np

from gridwright_voice.errors import EngineUnavailable
from gridwright_voice.hub import SMART_TURN, find_or_download
from gridwright_voice.logging import get_logger

log = get_logger("gridwright_voice.turn")

SAMPLE_RATE = 16000
WINDOW_S = 8  # what Smart Turn hears: the last seconds of the turn
MEL_BINS = 80
MEL_FRAMES = WINDOW_S * 100


@runtime_checkable
class TurnDetector(Protocol):
    """A blocking engine, shared by all streams and called on a worker thread."""

    @property
    def name(self) -> str: ...

    def load(self) -> None: ...

    def finished(self, audio: np.ndarray) -> float:
        """How likely it is, from 0 to 1, that the speaker is done. ``audio``: 16 kHz, the turn with its pause."""
        ...


class SmartTurn:
    """Pipecat's Smart Turn v3.2: a Whisper-tiny encoder of 8 MB, trained for this in 23 languages.

    It takes Whisper's log-mel features of the last eight seconds, with silence in front of what is shorter.
    """

    name = SMART_TURN.name

    def __init__(self, models_dir: Path) -> None:
        self._models_dir = models_dir
        self._lock = threading.Lock()
        self._session: Any = None
        self._features: Any = None

    def load(self) -> None:
        with self._lock:
            if self._session is not None:
                return
            started = time.perf_counter()
            try:
                import onnxruntime
                from faster_whisper.feature_extractor import FeatureExtractor
            except ImportError as exc:
                raise EngineUnavailable("Smart Turn needs the 'stt' extra (onnxruntime, faster-whisper)") from exc
            try:
                folder = find_or_download(SMART_TURN, self._models_dir)
                options = onnxruntime.SessionOptions()
                options.intra_op_num_threads = 1
                options.inter_op_num_threads = 1
                options.log_severity_level = 4
                session = onnxruntime.InferenceSession(
                    str(folder / SMART_TURN.files[0]), sess_options=options, providers=["CPUExecutionProvider"]
                )
            except Exception as exc:  # the hub, the network, a damaged file
                raise EngineUnavailable(f"Could not load {SMART_TURN.name}: {exc}") from exc
            self._features = FeatureExtractor(
                feature_size=MEL_BINS, sampling_rate=SAMPLE_RATE, hop_length=160, chunk_length=WINDOW_S, n_fft=400
            )
            self._session = session
            log.info("turn_model_loaded", model=self.name, seconds=round(time.perf_counter() - started, 2))

    def finished(self, audio: np.ndarray) -> float:
        self.load()
        window = WINDOW_S * SAMPLE_RATE
        heard = audio[-window:]
        heard = np.concatenate([np.zeros(window - len(heard), dtype=np.float32), heard])
        heard = (heard - heard.mean()) / np.sqrt(heard.var() + 1e-7)  # as the model was trained
        features = self._features(heard.astype(np.float32), padding=0)[:, :MEL_FRAMES].astype(np.float32)
        return float(np.asarray(self._session.run(None, {"input_features": features[None]})[0]).reshape(-1)[0])


@dataclass
class FakeTurn:
    """Scripted answers for tests, one per question; the last one is repeated."""

    answers: Sequence[float] = (1.0,)
    fail: bool = False
    asked: list[int] = field(default_factory=list)  # samples of each question
    name: str = "fake-turn"

    def load(self) -> None:
        return None

    def finished(self, audio: np.ndarray) -> float:
        self.asked.append(len(audio))
        if self.fail:
            raise RuntimeError("fake failure")
        return self.answers[min(len(self.asked), len(self.answers)) - 1]
