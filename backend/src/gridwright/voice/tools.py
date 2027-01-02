"""The voice agent's tools as the model is told of them (docs/voice-agent.md section 6). :mod:`gridwright.voice.toolbox`
checks the calls and carries them out.

* view tools: what the user sees;
* drawing tools: equipment on the feeder on screen, drawn step by step (section 8);
* lookups: ``find`` tells what the app knows, ``look`` gives a picture of the screen; the model then goes on (section 4);
* the camera's, for a browser that has one (section 9): ``read_sketch``, and ``look`` at what the user shows;
* talk tools: ``plan_network`` hands planning work to the chat turn (studies, checks, designs, questions about the
  network); ``replies`` is about the app's own voice; answer, ask, nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from gridwright.voice.actions import PANELS, ZOOM_STEPS
from gridwright.voice.drawing.draft import DRAW_KINDS
from gridwright.voice.selectors import KINDS


def _fn(
    name: str, description: str, properties: dict[str, Any], required: Sequence[str] = ()
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": list(required)},
        },
    }


_TARGET_FIELDS: dict[str, Any] = {
    "id": {"type": "string", "description": "an id that was said, e.g. TR-7 or BRK-1"},
    "kind": {"type": "string", "enum": list(KINDS)},
    "rating_kva": {"type": "number", "description": "a rating said in kVA"},
    "rating_a": {"type": "number", "description": "a rating said in amperes"},
    "label": {"type": "string", "description": "a place or name said for it, e.g. school road"},
    "ordinal": {"type": "integer", "description": "1 = the first, 2 = the second, -1 = the last"},
    "all": {"type": "boolean", "description": "true for all, every, each"},
    "which": {"type": "string", "enum": ["selected"], "description": "only for it / its / this one"},
}


def _target(description: str) -> dict[str, Any]:
    return {"type": "object", "description": description, "properties": _TARGET_FIELDS}


TARGET = _target(
    "The element, described with what the user said: an id if one was said, else kind, rating or label. "
    "The app finds it. which='selected' is only for 'it', 'its', 'this one', 'that one'."
)
OVERLAYS = ("voltage", "loading", "losses", "hosting capacity", "fault current", "unbalance", "harmonics")


def _panel_tools(*, camera: bool = False) -> list[dict[str, Any]]:
    names = [p for p in PANELS if camera or p != "camera"]
    return [
        _fn(
            "open_panel",
            "Open or show a panel: chat (the assistant, the chatbot), drawer (the side panel), hierarchy, layers, search, "
            "findings (the list of problems found), properties, map_toolbar (the tools: the toolbar at the bottom), help "
            f"(the list of what can be said){', camera' if camera else ''}.",
            {"panel": {"type": "string", "enum": names}},
            ["panel"],
        ),
        _fn(
            "close_panel",
            "Close or hide a panel, by the same names; 'all' for everything.",
            {"panel": {"type": "string", "enum": [*names, "all"]}},
            ["panel"],
        ),
    ]


VIEW_TOOLS: list[dict[str, Any]] = [
    _fn(
        "show_feeder",
        "Open, load, bring up or go to a feeder, by its name or code.",
        {
            "feeder": {
                "type": "string",
                "description": "only the feeder's name or code, in the words that were said",
            },
            "view": {
                "type": "string",
                "enum": ["map", "schematic"],
                "description": "only if a view was said",
            },
        },
        ["feeder"],
    ),
    _fn(
        "set_view",
        "Switch between the map (geographic view) and the schematic (single-line diagram, SLD, one-line drawing).",
        {"view": {"type": "string", "enum": ["map", "schematic"]}},
        ["view"],
    ),
    _fn(
        "zoom",
        "Zoom the whole view. Give exactly one: step 'in' (closer), 'out' (further away) or 'fit' (everything "
        "visible); or level, when a map level was said (0-22); or percent, when a percentage was said (10-800).",
        {
            "step": {"type": "string", "enum": list(ZOOM_STEPS)},
            "level": {"type": "number"},
            "percent": {"type": "number"},
        },
    ),
    _fn(
        "zoom_to",
        "Go to one element, or show where it is: move the view to it and get close to it.",
        {"target": TARGET},
        ["target"],
    ),
    _fn("select", "Select, pick, mark or highlight one or more elements.", {"target": TARGET}, ["target"]),
    _fn("clear_selection", "Deselect: nothing stays selected.", {}),
    _fn(
        "show_properties",
        "Show one element's properties: its details, settings, data or rating.",
        {"target": TARGET},
        ["target"],
    ),
    *_panel_tools(),
    _fn(
        "show_overlay",
        "Colour the map by results a study has already computed. To compute something, use plan_network.",
        {"overlay": {"type": "string", "enum": list(OVERLAYS)}},
        ["overlay"],
    ),
    _fn("clear_overlay", "Take the study's colours or results off the map.", {}),
]

DRAW_TOOLS: list[dict[str, Any]] = [
    _fn(
        "add",
        "Draw, add, put or place equipment on the feeder on screen. One call per kind of equipment, in the order said. "
        "Give only what was said; the app works out the rest or asks.",
        {
            "kind": {"type": "string", "enum": list(DRAW_KINDS)},
            "count": {"type": "integer", "description": "how many, if more than one"},
            "at": _target(
                "Only if a place was said: the element it goes on, at, after or from. Without a place the app goes on "
                "from what was drawn last or is selected."
            ),
            "each": {"type": "boolean", "description": "true if it goes on each of several elements"},
            "rating": {"type": "string", "description": "the size as said, with its unit: 250 kVA, 40 kW"},
            "type": {"type": "string", "description": "a type, if said: single phase, copper, 95 sq mm, 10K"},
            "length": {"type": "string", "description": "a line's or cable's length, if said: 200 metres"},
            "orientation": {"type": "string", "enum": ["vertical", "horizontal"], "description": "if said"},
            "direction": {
                "type": "string",
                "enum": ["north", "south", "east", "west"],
                "description": "where a line goes on the map, if said",
            },
            "energy": {"type": "string", "description": "what a battery stores, if said: 100 kWh"},
            "name": {"type": "string", "description": "a name it is to have, if said"},
        },
        ["kind"],
    ),
    _fn(
        "connect",
        "Join two elements that are both there already with a new line or cable.",
        {
            "from": _target("The element at one end."),
            "to": _target("The element at the other end."),
            "kind": {"type": "string", "enum": ["line", "cable"]},
            "type": {"type": "string", "description": "the conductor, if said"},
            "length": {"type": "string", "description": "if said"},
        },
        ["from", "to"],
    ),
    _fn(
        "change",
        "Change, set, make or rename one property of equipment that is there: its rating, type, length, name, a busbar's "
        "orientation, or a setting such as the tap position.",
        {
            "target": TARGET,
            "property": {"type": "string", "description": "rating, type, length, name, tap position, ..."},
            "value": {"type": "string", "description": "the new value as said, with its unit: 630 kVA"},
        },
        ["target", "property", "value"],
    ),
    _fn(
        "set_state",
        "Open or close switchgear: a breaker, switch, isolator, fuse or recloser. Also switch it off (open) or on "
        "(closed). Not for panels, views or feeders.",
        {"target": TARGET, "state": {"type": "string", "enum": ["open", "closed"]}},
        ["target", "state"],
    ),
    _fn("remove", "Delete, remove or take away equipment.", {"target": TARGET}, ["target"]),
    _fn(
        "undo",
        "Take back the last change to the network.",
        {"steps": {"type": "integer", "description": "how many changes, if more than one"}},
    ),
]

FIND = _fn(
    "find",
    "Look up what is on the feeder on screen: how many there are, which one, how big, how long, open or closed, what feeds "
    "it, what is behind it. For a question about equipment, and before a request that depends on it ('the biggest', 'the "
    "longest', 'the open one', 'if it is closed'). You get the facts and then go on.",
    {
        "target": _target(
            "What to look up: a kind with all=true, or one element by id, name or rating. Leave it out for the feeder as a "
            "whole."
        )
    },
)
LOOK = _fn(
    "look",
    "Get a picture of the map or the diagram as the user sees it. Only for what a picture alone can tell: how it looks, what "
    "is around it on the map (roads, buildings, water), whether something is crowded or overlaps.",
    {"question": {"type": "string", "description": "what to look for"}},
    ["question"],
)
LOOK_AROUND = _fn(  # with a camera
    "look",
    "Get a picture: of the screen (the map or the diagram as the user sees it), or of what the user shows to the camera. Only "
    "for what a picture alone can tell.",
    {
        "question": {"type": "string", "description": "what to look for"},
        "source": {
            "type": "string",
            "enum": ["screen", "camera", "clip"],
            "description": "camera: what the user holds up or points it at now. clip: the camera's last seconds, for a "
            "movement: what they trace or point along. screen, if left out",
        },
    },
    ["question"],
)
READ_SKETCH = _fn(
    "read_sketch",
    "Bring the drawing the user shows to the camera into the app: a sketch or a printed single-line diagram on paper becomes a "
    "new feeder, which the user checks first. Not for a nameplate, a device or a question about a page: that is look.",
    {
        "name": {"type": "string", "description": "the new feeder's name, if said"},
        "substation": {"type": "string", "description": "the substation it belongs to, if said"},
        "voltage": {"type": "string", "description": "its voltage, if said: 11 kV"},
    },
)

TALK_TOOLS: list[dict[str, Any]] = [
    _fn(
        "plan_network",
        "Work for the planning assistant: run a study, calculate, check or validate; a what-if; design a whole feeder or "
        "let the assistant plan something; and any question that takes more than find knows (voltage drop, overloads, "
        "cost, what happens if). Pass the request as one clear instruction with the ids and numbers that were said and the "
        "feeder on screen.",
        {"request": {"type": "string"}},
        ["request"],
    ),
    _fn(
        "answer",
        "Answer a question in one or two short sentences, only from what you were given: Screen, Selected, the result of "
        "find or a picture.",
        {"text": {"type": "string"}},
        ["text"],
    ),
    _fn(
        "ask_user",
        "Ask one short question when you cannot tell what is wanted.",
        {"question": {"type": "string"}},
        ["question"],
    ),
    _fn(
        "replies",
        "Your own voice, which reads your replies aloud. repeat: say the last reply once more. silent: do not read them aloud "
        "any more. aloud: speak, or speak again.",
        {"how": {"type": "string", "enum": ["repeat", "silent", "aloud"]}},
        ["how"],
    ),
    _fn("nothing", "The words are no request: only yes, no, okay, stop, cancel, thanks, or noise.", {}),
]

TOOLS: list[dict[str, Any]] = [*VIEW_TOOLS, *DRAW_TOOLS, FIND, *TALK_TOOLS]


def _name(tool: dict[str, Any]) -> str:
    return str(tool["function"]["name"])


def _names(tools: Sequence[dict[str, Any]]) -> frozenset[str]:
    return frozenset(_name(t) for t in tools)


_WITH_CAMERA = {_name(t): t for t in (*_panel_tools(camera=True), LOOK_AROUND)}


def with_camera(tools: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """``tools`` for a browser that has a camera."""
    return [*(_WITH_CAMERA.get(_name(t), t) for t in tools), READ_SKETCH]


TOOL_NAMES = _names([*TOOLS, LOOK, READ_SKETCH])
DRAW_TOOL_NAMES = _names(DRAW_TOOLS)
LOOKUPS = _names([FIND, LOOK])  # the model goes on once it has their result
