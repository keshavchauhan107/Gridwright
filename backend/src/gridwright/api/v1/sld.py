"""Single-line diagram endpoints that do not belong to one feeder."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from gridwright.sld.document import symbol_catalogue

router = APIRouter(prefix="/sld", tags=["sld"])


@router.get("/symbols")
async def symbols() -> dict[str, Any]:
    """The symbol catalogue of the SLD editor (docs/nahb-schema/sld-symbols.json): every symbol kind with its
    drawing, pins, state fields and parameters."""
    return symbol_catalogue()
