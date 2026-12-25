"""Settings from the environment (``SLDV_*``) and an optional ``.env`` next to the project or in the cwd."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[2]


def _read_dotenv() -> dict[str, str]:
    values: dict[str, str] = {}
    for p in (PROJECT_DIR / ".env", Path.cwd() / ".env"):
        if p.is_file():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    values.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return values


def _keys(inline: str, file: str) -> list[str]:
    keys = [k.strip() for k in inline.split(",") if k.strip()]
    if file:
        p = Path(file)
        if not p.is_absolute():
            p = PROJECT_DIR / p
        if p.is_file():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.split("#", 1)[0].strip()
                if line:
                    keys.append(line)
    return keys


@dataclass
class Settings:
    provider: str = "openrouter"  # openrouter | openai | huggingface | ollama | gemini | anthropic | local | custom
    base_url: str | None = None
    api_keys: list[str] = field(default_factory=list)
    # ensemble: votes are spread round-robin over these models (different models make different mistakes)
    models: list[str] = field(default_factory=lambda: ["~anthropic/claude-sonnet-latest", "openai/gpt-4.1"])
    votes: int = 3  # independent readings per call; 1 = cheapest
    verify_rounds: int = 1  # render-and-critique rounds (0 = off)
    critic_votes: int = 2  # a critic patch is applied only when this many critics agree
    tile_px: int = 1400  # sheets larger than this are also read in overlapping tiles at full resolution
    max_tokens: int = 8000
    temperature: float = 0.0
    timeout_s: float = 180.0
    cache_dir: Path | None = PROJECT_DIR / ".cache"
    send_clean_image: bool = True  # also send the unmarked image (marks can hide small writing)
    # local reader (model "local::..." or provider "local"): no language model, see gridwright_vision.local
    ocr: str = "auto"  # auto | rapidocr | easyocr | paddleocr | tesseract | none
    detector_weights: str | None = None  # YOLO weights trained with ``gridwright-vision train``; None = shape rules
    detector_conf: float = 0.25

    @classmethod
    def from_env(cls, **overrides) -> Settings:
        env = {**_read_dotenv(), **os.environ}
        g = lambda k, d="": env.get(f"SLDV_{k}", d)  # noqa: E731
        s = cls()
        s.provider = g("PROVIDER", s.provider)
        s.base_url = g("BASE_URL") or None
        s.api_keys = _keys(g("API_KEYS"), g("API_KEYS_FILE"))
        if not s.api_keys:  # the usual provider variables
            fallback = {
                "openrouter": "OPENROUTER_API_KEY",
                "openai": "OPENAI_API_KEY",
                "anthropic": "ANTHROPIC_API_KEY",
                "huggingface": "HF_TOKEN",
                "gemini": "GEMINI_API_KEY",
            }.get(s.provider)
            if fallback and env.get(fallback):
                s.api_keys = [env[fallback]]
        if g("MODELS"):
            s.models = [m.strip() for m in g("MODELS").split(",") if m.strip()]
        elif s.provider == "local":
            s.models = ["local::reader"]
        s.ocr = g("OCR", s.ocr)
        s.detector_weights = g("DETECTOR") or None
        if g("DETECTOR_CONF"):
            s.detector_conf = float(g("DETECTOR_CONF"))
        for name, conv in (("votes", int), ("verify_rounds", int), ("critic_votes", int), ("tile_px", int),
                           ("max_tokens", int), ("temperature", float), ("timeout_s", float)):  # fmt: skip
            if g(name.upper()):
                setattr(s, name, conv(g(name.upper())))
        if g("CACHE_DIR"):
            s.cache_dir = None if g("CACHE_DIR").lower() in ("off", "none", "0") else Path(g("CACHE_DIR"))
        for k, v in overrides.items():
            if v is not None:
                setattr(s, k, v)
        if overrides.get("provider") == "local" and not overrides.get("models"):
            s.models = ["local::reader"]  # an explicit local provider wins over SLDV_MODELS
        return s
