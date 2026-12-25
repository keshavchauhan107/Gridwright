"""FastAPI dependencies. The composition root (``gridwright.services.container``) is attached in ``gridwright.main``."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.services.container import Services


def get_services(request: Request) -> Services:
    services: Services | None = getattr(request.app.state, "services", None)
    if services is None:
        raise DependencyUnavailableError("Application is still starting")
    return services


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


ServicesDep = Annotated[Services, Depends(get_services)]
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
