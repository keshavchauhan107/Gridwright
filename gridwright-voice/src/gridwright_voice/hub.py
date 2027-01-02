"""Files of the small models beside Whisper, from the Hugging Face hub: end-of-turn detection and the voice.

Each one is pinned to a commit, so what runs here changes only with this file. Files that are on disk are used without
asking the hub, as for Whisper (``stt.locate_model``).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gridwright_voice.errors import EngineUnavailable
from gridwright_voice.logging import get_logger

log = get_logger("gridwright_voice.hub")


@dataclass(frozen=True)
class HubModel:
    """One repository of the hub at one commit, and the files of it that are used."""

    name: str  # as ``models pull`` knows it
    repo: str
    revision: str
    files: tuple[str, ...]
    megabytes: int


SMART_TURN = HubModel(
    name="smart-turn-v3.2",
    repo="pipecat-ai/smart-turn-v3",
    revision="f766f81d3cfdf7737ac64aad813d91bbfd56bf93",
    files=("smart-turn-v3.2-cpu.onnx",),
    megabytes=9,
)
VOICES = ("F1", "F2", "F3", "F4", "F5", "M1", "M2", "M3", "M4", "M5")
SUPERTONIC = HubModel(
    name="supertonic-3",
    repo="Supertone/supertonic-3",
    revision="724fb5abbf5502583fb520898d45929e62f02c0b",
    files=(
        "onnx/duration_predictor.onnx",
        "onnx/text_encoder.onnx",
        "onnx/vector_estimator.onnx",
        "onnx/vocoder.onnx",
        "onnx/tts.json",
        "onnx/unicode_indexer.json",
        *(f"voice_styles/{voice}.json" for voice in VOICES),
    ),
    megabytes=401,
)
HUB_MODELS = {model.name: model for model in (SMART_TURN, SUPERTONIC)}

# ``huggingface_hub.snapshot_download``, or a test double with the same keyword arguments.
Snapshot = Callable[..., Any]


def hf_env() -> None:
    """No telemetry with model downloads; nothing about the user goes out with them."""
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


def _snapshot() -> Snapshot:
    hf_env()
    try:
        from huggingface_hub import snapshot_download
    except ImportError as exc:
        raise EngineUnavailable("Install the 'stt' extra to download models") from exc
    return snapshot_download


def locate(model: HubModel, models_dir: str | os.PathLike[str], snapshot: Snapshot | None = None) -> Path | None:
    """The folder with the model's files, or ``None`` when one of them is not here. Never touches the network.

    The files are named to the hub client too: it takes a folder without the rest of the repository for incomplete."""
    try:
        fetch = snapshot or _snapshot()
        folder = Path(
            fetch(
                model.repo,
                revision=model.revision,
                cache_dir=str(models_dir),
                allow_patterns=list(model.files),
                local_files_only=True,
            )
        )
    except Exception:  # not in the cache: a hub-specific error
        return None
    return folder if all((folder / name).is_file() for name in model.files) else None


def download(model: HubModel, models_dir: str | os.PathLike[str], snapshot: Snapshot | None = None) -> Path:
    """The folder with the model's files, fetched from the hub as far as they are missing."""
    fetch = snapshot or _snapshot()
    os.makedirs(models_dir, exist_ok=True)
    log.info("model_download", model=model.name, megabytes=model.megabytes)
    return Path(fetch(model.repo, revision=model.revision, cache_dir=str(models_dir), allow_patterns=list(model.files)))


def find_or_download(model: HubModel, models_dir: str | os.PathLike[str], snapshot: Snapshot | None = None) -> Path:
    return locate(model, models_dir, snapshot) or download(model, models_dir, snapshot)
