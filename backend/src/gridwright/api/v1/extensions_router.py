"""Routers contributed by the agent, geo and knowledge phases."""

from __future__ import annotations

from fastapi import APIRouter

from gridwright.api.v1 import chat, geo, sketches


def routers() -> list[APIRouter]:
    return [chat.router, geo.router, geo.knowledge_router, sketches.router]
