"""Settings (environment variables with the GRIDWRIGHT_STUDY_ prefix, or gridwright-study/.env)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GRIDWRIGHT_STUDY_", env_file=PROJECT_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    host: str = "127.0.0.1"
    port: int = 8095
    log_level: str = "INFO"
    log_json: bool = False

    results_dir: Path = PROJECT_DIR / "var" / "results"
    database_url: str | None = None
    database_schema: str = "gridwright_study"

    workers: int = 2
    study_timeout_seconds: float = 600.0

    vmin_pu: float = 0.95
    vmax_pu: float = 1.05
    line_loading_max_pct: float = 100.0
    transformer_loading_max_pct: float = 100.0
    unbalance_max_pct: float = 2.0  # voltage unbalance factor (IEC 61000-2-2 planning level)
    fault_margin_min_pct: float = 20.0

    defaults_file: Path = PROJECT_DIR / "defaults" / "assumptions.yaml"
    api_key: str | None = None

    @field_validator("database_url", "api_key", mode="before")
    @classmethod
    def _blank(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("results_dir", "defaults_file", mode="after")
    @classmethod
    def _absolute(cls, value: Path) -> Path:
        return value if value.is_absolute() else PROJECT_DIR / value

    def limits(self) -> dict[str, float]:
        return {
            "vmin_pu": self.vmin_pu,
            "vmax_pu": self.vmax_pu,
            "line_loading_max_pct": self.line_loading_max_pct,
            "transformer_loading_max_pct": self.transformer_loading_max_pct,
            "unbalance_max_pct": self.unbalance_max_pct,
            "fault_margin_min_pct": self.fault_margin_min_pct,
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()


def region_at(lonlat: tuple[float, float] | None) -> dict[str, Any]:
    """Regional defaults (``assumptions.yaml#regions``: climate, economics) for a place; ``{}`` when none applies."""
    if lonlat is None:
        return {}
    for region in (load_defaults().get("regions") or {}).values():
        west, south, east, north = region["bbox"]
        if west <= lonlat[0] <= east and south <= lonlat[1] <= north:
            return dict(region)
    return {}


@lru_cache
def load_defaults(path: str | None = None) -> dict[str, Any]:
    """The defaults used for missing data (``defaults/assumptions.yaml``). Read once: studies ask per device."""
    file = Path(path) if path else get_settings().defaults_file
    return yaml.safe_load(file.read_text(encoding="utf-8"))
