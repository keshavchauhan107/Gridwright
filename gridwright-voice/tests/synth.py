"""Synthetic audio and helpers for the tests.

Tone bursts stand in for speech and zeros for silence. With ``EnergyVad`` that is deterministic, so segmentation and
timing are asserted exactly, without a model or the network.
"""

from __future__ import annotations

import io
import json
import wave
from pathlib import Path
from typing import Any

import numpy as np
from jsonschema import Draft202012Validator

from gridwright_voice.config import Settings

SR = 16000
FRAME_MS = 32  # one VAD frame (512 samples)
CONTRACTS = Path(__file__).resolve().parents[1] / "docs" / "contracts"


def tone(ms: float, freq: float = 440.0, amp: float = 0.3) -> np.ndarray:
    n = int(SR * ms / 1000)
    return (amp * np.sin(2 * np.pi * freq * np.arange(n) / SR)).astype(np.float32)


def silence(ms: float) -> np.ndarray:
    return np.zeros(int(SR * ms / 1000), dtype=np.float32)


def clip(*parts: np.ndarray) -> np.ndarray:
    return np.concatenate(parts).astype(np.float32)


def chunks(audio: np.ndarray, ms: int = 40) -> list[np.ndarray]:
    step = int(SR * ms / 1000)
    return [audio[i : i + step] for i in range(0, len(audio), step)]


def wav_bytes(audio: np.ndarray, rate: int = SR, channels: int = 1) -> bytes:
    data = np.clip(audio, -1, 32767 / 32768)
    if channels > 1:
        data = np.repeat(data[:, None], channels, axis=1).reshape(-1)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((data * 32768).astype("<i2").tobytes())
    return buf.getvalue()


def make_settings(**overrides: Any) -> Settings:
    """Settings isolated from a developer's .env: energy VAD, no preload, no key unless given."""
    base: dict[str, Any] = {"vad": "energy", "preload": False, "api_key": None, "log_level": "WARNING"}
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[call-arg]  # pydantic-settings init kwarg


def validator(schema_file: str, ref: str) -> Draft202012Validator:
    """A validator for one ``$defs`` entry of a contract schema."""
    schema = json.loads((CONTRACTS / schema_file).read_text(encoding="utf-8"))
    sub = {k: v for k, v in schema.items() if k not in ("oneOf", "title", "description")}
    sub["$ref"] = f"#/$defs/{ref}"
    return Draft202012Validator(sub)


class EventLog:
    """Collects emitted events; each one is validated against the contract as it arrives."""

    def __init__(self, check: Draft202012Validator) -> None:
        self.events: list[dict[str, Any]] = []
        self._check = check

    async def __call__(self, event: dict[str, Any]) -> None:
        self._check.validate(event)
        self.events.append(event)

    def types(self) -> list[str]:
        return [e["type"] for e in self.events]

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e["type"] == kind]
