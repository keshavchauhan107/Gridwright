"""Settings (environment variables with the GRIDWRIGHT_3D_ prefix, or gridwright-3d/.env)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_DIR = Path(__file__).resolve().parents[2]

COPERNICUS = (
    "Copernicus DEM GLO-30: © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018, provided under "
    "COPERNICUS by the European Union and ESA; all rights reserved"
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GRIDWRIGHT_3D_", env_file=PROJECT_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    host: str = "127.0.0.1"
    port: int = 8097
    log_level: str = "INFO"
    api_key: str | None = None

    # Folder with elevation models (GeoTIFF, metres). Unset: scenes stand on flat ground.
    terrain_dir: Path | None = None
    terrain_credit: str = COPERNICUS

    # Buildings and streets for the clearance check: the TileJSON document of vector tiles in the OpenMapTiles schema.
    # They are fetched from the internet when a check needs them. Blank: checks look at the ground only.
    surroundings_url: str | None = "https://tiles.openfreemap.org/planet"
    surroundings_credit: str = "OpenFreeMap © OpenMapTiles, data from OpenStreetMap contributors"

    # Caches: what is missing is made or fetched again. Not in the project folder, which may be synchronised.
    scenes_dir: Path = Path.home() / ".cache" / "gridwright-3d" / "scenes"
    tiles_dir: Path = Path.home() / ".cache" / "gridwright-3d" / "tiles"
    scenes_keep: int = 30  # the oldest scenes beyond this many are deleted
    workers: int = 1

    # Captures of real places (Gaussian splats). Not a cache: what is deleted here is gone.
    captures_dir: Path = Path.home() / ".gridwright-3d" / "captures"
    capture_mb: int = 4000  # largest file that can be uploaded

    rules_file: Path = PROJECT_DIR / "defaults" / "construction.yaml"
    library_file: Path = PROJECT_DIR / "assets" / "library.yaml"

    @field_validator("terrain_dir", "api_key", "surroundings_url", mode="before")
    @classmethod
    def _blank(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator(
        "scenes_dir", "tiles_dir", "captures_dir", "rules_file", "library_file", "terrain_dir", mode="after"
    )
    @classmethod
    def _absolute(cls, value: Path | None) -> Path | None:
        return value if value is None or value.is_absolute() else PROJECT_DIR / value


@lru_cache
def get_settings() -> Settings:
    return Settings()
