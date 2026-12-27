"""UI action types the browser applies (``UiAction`` in ``frontend/src/app/core/models.ts``).

The catalogue's ``ui`` commands may only emit these; a test parses ``models.ts`` and checks that both lists match
(docs/voice-control.md section 6.1).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

# The chat agents' actions: ten from before voice control, and the clearance check of the 3D view.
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
    "show_clearances",  # {feeder}: the 3D view with the clearance check open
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
# Added with the voice agent (V4, docs/voice-agent.md section 12). Elements are named by their ref, as validation
# findings name them: "<device type>:<id>" (transformer:TR-7), "node:<id>", "section:<id>".
AGENT_UI_ACTION_TYPES: tuple[str, ...] = (
    "select_elements",  # {ids: [ref, ...]}: select them on the map and in the diagram
    "zoom_to_element",  # {id: ref}: frame it
    "open_properties",  # {id: ref}: select it and open its properties
)
# Drawing by voice (V4.3): the network of a feeder changed on the server. {feeder, ids: [ref, ...]}: load it again, then
# select and frame what was drawn or changed.
DRAW_UI_ACTION_TYPES: tuple[str, ...] = ("network_changed",)
# The camera (V4.5). {name?, substation?, voltage_kv?}: photograph the drawing in front of it and import it.
CAMERA_UI_ACTION_TYPES: tuple[str, ...] = ("read_sketch",)
UI_ACTION_TYPES: frozenset[str] = frozenset(
    EXISTING_UI_ACTION_TYPES
    + VOICE_UI_ACTION_TYPES
    + AGENT_UI_ACTION_TYPES
    + DRAW_UI_ACTION_TYPES
    + CAMERA_UI_ACTION_TYPES
)

# What the agent may do before the transcript is there: actions that only change what is shown. Listed one by one, so
# an action added later waits for the transcript unless it is put here on purpose.
VIEW_ONLY_ACTION_TYPES: frozenset[str] = frozenset(
    {
        "set_view",
        "zoom",
        "open_panel",
        "close_panel",
        "clear_selection",
        "focus_feeder",
        "show_overlay",
        "clear_overlay",
    }
    | set(AGENT_UI_ACTION_TYPES)
)

# Values the new actions accept.
VIEWS = ("geo", "schematic")
ZOOM_STEPS = ("in", "out", "fit")
PANELS = (
    "chat",
    "drawer",
    "hierarchy",
    "layers",
    "search",
    "findings",
    "properties",
    "map_toolbar",
    "help",
    "camera",
)


def turns_camera_on(actions: Iterable[dict[str, Any]]) -> bool:
    return any(a.get("type") == "open_panel" and a.get("panel") == "camera" for a in actions)


def uses_camera(actions: Iterable[dict[str, Any]]) -> bool:
    """Whether the camera goes on or a picture of it is taken: only for words that were surely said."""
    actions = list(actions)
    return turns_camera_on(actions) or any(a.get("type") in CAMERA_UI_ACTION_TYPES for a in actions)
