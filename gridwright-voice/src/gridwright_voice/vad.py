"""Voice activity detection: a speech probability for each 32 ms frame of 16 kHz audio.

The segmenter in ``session.py`` only needs that probability, so the detector is a small Protocol. Silero (the ONNX
model faster-whisper ships, run by onnxruntime) is the real one; ``EnergyVad`` is a numpy fallback that also makes the
tests independent of any model.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import numpy as np

from gridwright_voice.errors import EngineUnavailable

FRAME_SAMPLES = 512  # 32 ms at 16 kHz: the only window Silero v5/v6 accepts at this rate
SILERO_CONTEXT = 64  # samples of the previous frame Silero expects in front of each frame


@runtime_checkable
class Vad(Protocol):
    """Speech probability per frame. One instance per stream: implementations keep state between frames."""

    name: str
    frame_samples: int

    def __call__(self, frame: np.ndarray) -> float: ...

    def reset(self) -> None: ...


class EnergyVad:
    """RMS level against a fixed threshold, smoothed into a probability.

    Good enough for a headset in a quiet room and fully deterministic, which is why the tests use it. It cannot tell
    speech from a fan or a door, so production uses Silero.
    """

    name = "energy"
    frame_samples = FRAME_SAMPLES

    def __init__(self, threshold_db: float = -45.0) -> None:
        self.threshold_db = threshold_db

    def __call__(self, frame: np.ndarray) -> float:
        rms = float(np.sqrt(np.mean(np.square(frame, dtype=np.float64)))) if len(frame) else 0.0
        db = 20.0 * np.log10(max(rms, 1e-10))
        return float(1.0 / (1.0 + np.exp(-(db - self.threshold_db) / 2.0)))

    def reset(self) -> None:
        return None


def silero_model_path() -> Path:
    """The Silero ONNX bundled with the installed faster-whisper (``faster_whisper/assets``)."""
    try:
        from faster_whisper.utils import get_assets_path
    except ImportError as exc:
        raise EngineUnavailable("Silero VAD needs the 'stt' extra (faster-whisper)") from exc
    candidates = sorted(Path(get_assets_path()).glob("silero_vad*.onnx"))
    if not candidates:
        raise EngineUnavailable("No Silero VAD model in faster-whisper's assets")
    return candidates[-1]


@lru_cache(maxsize=1)
def _silero_session() -> Any:
    """One ONNX session for all streams: ``InferenceSession.run`` is thread-safe and the state lives in each Vad."""
    try:
        import onnxruntime
    except ImportError as exc:
        raise EngineUnavailable("Silero VAD needs onnxruntime (the 'stt' extra)") from exc
    opts = onnxruntime.SessionOptions()
    opts.inter_op_num_threads = 1
    opts.intra_op_num_threads = 1
    opts.enable_cpu_mem_arena = False
    opts.log_severity_level = 4
    return onnxruntime.InferenceSession(str(silero_model_path()), providers=["CPUExecutionProvider"], sess_options=opts)


class SileroVad:
    """Streaming Silero VAD v6 (the model faster-whisper bundles).

    The model takes ``[batch, 64 + 512]`` float32 (the last 64 samples of the previous frame, then the frame) and LSTM
    state ``h``, ``c`` of shape ``[1, 1, 128]``; it returns ``speech_probs [batch]`` and the next ``h``, ``c``.
    faster-whisper runs it over a whole file at once; here state and context are carried frame by frame. About 0.1 ms
    per frame on a laptop CPU, so it runs on the event loop.
    """

    name = "silero"
    frame_samples = FRAME_SAMPLES

    def __init__(self) -> None:
        self._session = _silero_session()
        self.reset()

    def reset(self) -> None:
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._context = np.zeros(SILERO_CONTEXT, dtype=np.float32)

    def __call__(self, frame: np.ndarray) -> float:
        if len(frame) != FRAME_SAMPLES:
            raise ValueError(f"SileroVad needs frames of {FRAME_SAMPLES} samples, got {len(frame)}")
        x = np.concatenate([self._context, frame.astype(np.float32, copy=False)])[None, :]
        prob, self._h, self._c = self._session.run(None, {"input": x, "h": self._h, "c": self._c})
        self._context = frame[-SILERO_CONTEXT:].astype(np.float32, copy=True)
        return float(np.asarray(prob).reshape(-1)[0])


def silero_available() -> bool:
    try:
        _silero_session()
    except EngineUnavailable:
        return False
    return True


VadFactory = Callable[[], Vad]


def make_vad_factory(kind: str = "auto", energy_threshold_db: float = -45.0) -> tuple[VadFactory, str]:
    """A factory that makes one detector per stream, and the name of the detector it makes."""
    if kind == "energy" or (kind == "auto" and not silero_available()):
        return (lambda: EnergyVad(energy_threshold_db)), "energy"
    if kind not in ("auto", "silero"):
        raise ValueError(f"Unknown VAD {kind!r}")
    _silero_session()  # fail now, not at the first stream
    return SileroVad, "silero"
