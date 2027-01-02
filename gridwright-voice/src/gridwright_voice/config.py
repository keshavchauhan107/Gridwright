"""Settings (environment variables with the GRIDWRIGHT_VOICE_ prefix, or gridwright-voice/.env).

Every knob that changes how speech is cut into utterances or which model runs lives here, so the main app and an
operator can tune latency against accuracy without code changes. ``docs/api.md`` lists them for the main app.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_DIR = Path(__file__).resolve().parents[2]

# Models are hundreds of MB: keep them out of the repo (OneDrive would sync and lock them).
DEFAULT_MODELS_DIR = Path.home() / ".cache" / "gridvoice-models"

CPU_DEFAULT_MODEL = "small"
CUDA_DEFAULT_MODEL = "large-v3-turbo"

Device = Literal["auto", "cpu", "cuda"]
Language = Literal["en", "hi", "auto"]
Voice = Literal["F1", "F2", "F3", "F4", "F5", "M1", "M2", "M3", "M4", "M5"]
VadKind = Literal["auto", "silero", "energy"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GRIDWRIGHT_VOICE_", env_file=PROJECT_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    host: str = "127.0.0.1"
    port: int = 8096
    log_level: str = "INFO"
    log_json: bool = False
    api_key: str | None = None

    # Speech-to-text
    model: str = "auto"  # auto | tiny | base | small | medium | large-v3 | large-v3-turbo | distil-large-v3 | a path
    device: Device = "auto"
    compute_type: str = "auto"  # auto -> float16 on CUDA, int8 on CPU
    language: Language = "en"
    beam_size: int = Field(default=5, ge=1, le=10)  # for finals the quick pass is unsure of (docs/models.md section 5)
    # 0 = one thread per core, at most 8 (stt.cpu_threads)
    cpu_threads: int = Field(default=0, ge=0)
    raise_priority: bool = True  # `serve` runs before ordinary processes, on Windows (stt.raise_priority)
    stt_workers: int = Field(default=1, ge=1, le=8)  # bounded executor for blocking CTranslate2 calls
    models_dir: Path = DEFAULT_MODELS_DIR
    preload: bool = True

    # Streaming and segmentation
    vad: VadKind = "auto"  # auto = Silero when onnxruntime and faster-whisper are installed, else energy
    vad_threshold: float = Field(default=0.5, gt=0.0, lt=1.0)
    energy_threshold_db: float = -45.0
    partial_interval_ms: int = Field(default=600, ge=0)  # 0 = no partials
    silence_ms: int = Field(default=500, ge=100)  # ends an utterance, unless a turn detector says otherwise
    # auto: a small model (Smart Turn, 9 MB, needs the stt extra) says after ``turn_ms`` of silence whether the speaker
    # is done. A yes ends the utterance then; a no waits for ``pause_ms`` of silence; if it is less sure of either than
    # ``turn_threshold``, ``silence_ms`` decides as it does alone (off). docs/models.md, section 7, has the numbers.
    turn_detection: Literal["auto", "off"] = "auto"
    turn_ms: int = Field(default=250, ge=100)
    turn_threshold: float = Field(default=0.7, ge=0.5, lt=1.0)
    pause_ms: int = Field(default=1500, ge=100)
    min_speech_ms: int = Field(default=120, ge=0)  # a quick "no" has 190 ms after a browser's noise suppression
    max_utterance_s: float = Field(default=15.0, gt=0.5, le=30.0)  # Whisper's window is 30 s
    # Rate of stream audio when a start message gives none. The engine always runs at 16 kHz; other rates are resampled.
    sample_rate: int = Field(default=16000, ge=8000, le=48000)
    max_sessions: int = Field(default=4, ge=1)

    # Text to speech (needs the stt extra). auto: loaded, and the first time downloaded (0.4 GB), when a client asks for
    # speech.
    tts: Literal["auto", "off"] = "auto"
    tts_voice: Voice = "F3"
    tts_speed: float = Field(default=1.05, ge=0.7, le=2.0)
    tts_steps: int = Field(default=5, ge=1, le=16)  # more are clearer and slower (docs/models.md, section 8)

    @field_validator("api_key", mode="before")
    @classmethod
    def _blank(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("models_dir", mode="after")
    @classmethod
    def _absolute(cls, value: Path) -> Path:
        return value if value.is_absolute() else PROJECT_DIR / value


@dataclass(frozen=True)
class ModelChoice:
    """The model, device and precision actually used, after ``auto`` is resolved."""

    model: str
    device: Literal["cpu", "cuda"]
    compute_type: str


def resolve_model(settings: Settings, cuda_devices: int) -> ModelChoice:
    """Resolve ``auto`` values. Pure, so it is tested without CTranslate2.

    CUDA gets ``large-v3-turbo`` in float16 (fast and accurate on a GPU); CPU gets ``small`` in int8, the largest model
    that keeps a short command under about a second on a laptop CPU.
    """
    auto_device: Literal["cpu", "cuda"] = "cuda" if cuda_devices > 0 else "cpu"
    device: Literal["cpu", "cuda"] = auto_device if settings.device == "auto" else settings.device
    model = settings.model
    if model == "auto":
        model = CUDA_DEFAULT_MODEL if device == "cuda" else CPU_DEFAULT_MODEL
    compute = settings.compute_type
    if compute == "auto":
        compute = "float16" if device == "cuda" else "int8"
    return ModelChoice(model=model, device=device, compute_type=compute)


def whisper_language(language: str | None) -> str | None:
    """Our ``auto`` is Whisper's ``None`` (detect per utterance)."""
    return None if not language or language == "auto" else language


@lru_cache
def get_settings() -> Settings:
    return Settings()
