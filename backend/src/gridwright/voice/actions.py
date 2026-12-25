"""UI action types the browser applies (``UiAction`` in ``frontend/src/app/core/models.ts``).

The catalogue's ``ui`` commands may only emit these; a test parses ``models.ts`` and checks that both lists match
(docs/voice-control.md section 6.1).
"""

from __future__ import annotations

# The ten actions the chat agents emitted before voice control.
EXISTING_UI_ACTION_TYPES: tuple[str, ...] = (
    "focus_feeder",
    "refresh_hierarchy",
    "fly_to",
    "show_route",
    "show_findings",
    "download",
    "open_sketch",
    "place_substation",
    "show_overlay",
    "clear_overlay",
)
# Added with voice control (V1). Also available to the chat agents and to director mode (?uiHook=1).
VOICE_UI_ACTION_TYPES: tuple[str, ...] = (
    "set_view",
    "zoom",
    "open_panel",
    "close_panel",
    "clear_selection",
    "clear_route",
)
UI_ACTION_TYPES: frozenset[str] = frozenset(EXISTING_UI_ACTION_TYPES + VOICE_UI_ACTION_TYPES)

# Values the new actions accept.
VIEWS = ("geo", "schematic")
ZOOM_STEPS = ("in", "out", "fit")
PANELS = ("chat", "drawer", "hierarchy", "layers", "search", "findings", "properties", "map_toolbar")
