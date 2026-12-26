"""The settings of the platform this ETL loads into."""

from __future__ import annotations

from functools import lru_cache

from gridwright.config import BACKEND_DIR, Settings


@lru_cache(maxsize=1)
def platform_settings() -> Settings:
    """The app's own settings, from ``backend/.env`` whatever folder the command runs in.

    The app reads ``.env`` from its working directory. Doing that here would quietly load into another database.
    """
    return Settings(_env_file=BACKEND_DIR / ".env")
