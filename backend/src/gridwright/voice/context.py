"""The screen context: what the user is looking at, sent with every chat message and every voice utterance.

It is a structured snapshot of the browser's ``WorkspaceStore`` signals, not a screenshot (docs/voice-control.md
sections 2 and 4). Every field is optional, unknown fields are dropped (``extra="ignore"``) and lists are cut to
their cap instead of being rejected, so a newer browser never breaks an older backend.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

SUMMARY_MAX_CHARS = 600
SELECTION_MAX = 50
SUMMARY_SELECTION_MAX = 10


class _Part(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ScreenItem(_Part):
    """One selected element (map or SLD), or the device whose properties panel is open."""

    type: str | None = Field(default=None, max_length=40)
    id: str = Field(max_length=128)
    label: str | None = Field(default=None, max_length=120)

    def ref(self) -> str:
        return f"{self.type}:{self.id}" if self.type else self.id


class Panels(_Part):
    chat: bool | None = None
    drawer: bool | None = None
    drawer_tab: str | None = Field(default=None, max_length=32)
    search: bool | None = None
    properties: bool | None = None
    findings: int | None = Field(default=None, ge=0)
    sketch_job: str | None = Field(default=None, max_length=64)
    map_toolbar: bool | None = None
    sld_strip: bool | None = None
    help: bool | None = None  # the "What can I say?" list


class MapState(_Part):
    center: tuple[float, float] | None = None
    zoom: float | None = None
    bbox: tuple[float, float, float, float] | None = None


class SldState(_Part):
    open: bool | None = None
    has_selection: bool | None = None
    status: str | None = Field(default=None, max_length=32)


class OverlayState(_Part):
    study_id: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, max_length=64)


class DrawCursor(_Part):
    """V2 (drawing by voice): the element new equipment is attached to, and the drawing direction."""

    element_id: str | None = Field(default=None, max_length=128)
    direction: str | None = Field(default=None, max_length=16)


class ScreenContext(_Part):
    """Replaces the old ``UiContext`` (``active_feeder``, ``view``) and keeps both fields."""

    view: str | None = Field(default=None, max_length=16)
    active_feeder: str | None = Field(default=None, max_length=64)
    active_feeder_name: str | None = Field(default=None, max_length=120)
    selection: list[ScreenItem] = Field(default_factory=list)
    selected: ScreenItem | None = None
    panels: Panels | None = None
    map: MapState | None = None
    sld: SldState | None = None
    tool: str | None = Field(default=None, max_length=64)
    overlay: OverlayState | None = None
    last_study_id: str | None = Field(default=None, max_length=64)
    draw_cursor: DrawCursor | None = None
    # "on" or "off"; None when the browser has none, or none is offered.
    camera: str | None = Field(default=None, max_length=16)

    @field_validator("selection", mode="before")
    @classmethod
    def _cap_selection(cls, value: Any) -> Any:
        if value is None:
            return []
        return list(value)[:SELECTION_MAX] if isinstance(value, list | tuple) else value

    @property
    def study_id(self) -> str | None:
        """The study whose results are on screen, else the last study run."""
        return (self.overlay.study_id if self.overlay else None) or self.last_study_id

    def summary(self) -> str:
        """``Screen: {...}``: one line of JSON for the agent prompt, at most 600 characters, or ``""`` when empty.

        Keys keep a fixed order, empty values are dropped, the selection is cut to 10 ids and ``map.bbox`` is left
        out. When the line is still too long, the least useful parts go first.
        """
        data = self._compact()
        if not data:
            return ""
        line = _line(data)
        for key in ("map", "panels", "sld", "draw_cursor", "selected", "active_feeder_name"):
            if len(line) <= SUMMARY_MAX_CHARS:
                break
            data.pop(key, None)
            line = _line(data)
        while len(line) > SUMMARY_MAX_CHARS and data.get("selection"):
            data["selection"] = data["selection"][:-1]
            if not data["selection"]:
                del data["selection"]
            line = _line(data)
        return line if len(line) <= SUMMARY_MAX_CHARS else line[: SUMMARY_MAX_CHARS - 1] + "…"

    def _compact(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "view": self.view,
            "active_feeder": self.active_feeder,
            "active_feeder_name": self.active_feeder_name,
            "selection": [s.ref() for s in self.selection[:SUMMARY_SELECTION_MAX]],
            "selection_count": len(self.selection) if len(self.selection) > SUMMARY_SELECTION_MAX else None,
            "selected": self.selected.ref() if self.selected else None,
            "panels": _clean(self.panels.model_dump()) if self.panels else None,
            "map": _clean(
                {
                    "center": [round(c, 5) for c in self.map.center] if self.map.center else None,
                    "zoom": round(self.map.zoom, 1) if self.map.zoom is not None else None,
                }
            )
            if self.map
            else None,
            "sld": _clean(self.sld.model_dump()) if self.sld else None,
            "tool": self.tool,
            "camera": self.camera,
            "overlay": _clean(self.overlay.model_dump()) if self.overlay else None,
            "last_study_id": self.last_study_id,
            "draw_cursor": _clean(self.draw_cursor.model_dump()) if self.draw_cursor else None,
        }
        return _clean(out)


def _clean(d: dict[str, Any]) -> dict[str, Any]:
    """Drop None, False, empty strings, lists and dicts (``0`` findings is kept out too: nothing to say)."""
    return {k: v for k, v in d.items() if v not in (None, False, "", [], {}, 0)}


def _line(data: dict[str, Any]) -> str:
    return "Screen: " + json.dumps(data, separators=(",", ":"), ensure_ascii=False)


def parse_context(raw: Any) -> ScreenContext:
    """A ScreenContext from untrusted JSON; anything invalid gives an empty context instead of an error."""
    if isinstance(raw, ScreenContext):
        return raw
    if not isinstance(raw, dict):
        return ScreenContext()
    try:
        return ScreenContext.model_validate(raw)
    except ValueError:
        return ScreenContext()
