"""The answer on the audio, and the transcript that comes after it (docs/voice-agent.md section 4).

The model that hears answers while Whisper still transcribes, and a view change goes to the browser at once. When the words
come, :func:`borne_out` holds them against it: a panel nobody named or a view nobody said was misheard. What the browser then
gets is :func:`beyond` it: the decision made on the words, without what is done already, and with what should not have been
done taken back.

The words can be wrong as well. :func:`ran_together` says when they have in one number what the model that listened kept
apart: its answer is the right one then. :func:`heard_otherwise` says when it caught a number or a name that they lack: the
model that reads then decides again, with both.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from typing import Any

from gridwright.llm.gateway import ToolCall
from gridwright.voice.actions import VIEW_ONLY_ACTION_TYPES, VIEWS
from gridwright.voice.context import Panels, ScreenContext
from gridwright.voice.drawing.amounts import UNIT_WORDS, quantity
from gridwright.voice.models import VoiceDecision
from gridwright.voice.slots import OVERLAY_WORDS, PANEL_WORDS, VIEW_WORDS, parse_number, words_to_digits


def _any(*words: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{'|'.join(words)})(?:s|es|d|ed|ing)?\b", re.I)


def _naming(names: dict[str, str]) -> dict[str, re.Pattern[str]]:
    """Every value a fixed map of words has -> the words for it."""
    return {v: _any(*(re.escape(w) for w, meant in names.items() if meant == v)) for v in set(names.values())}


_VIEW = _naming({**VIEW_WORDS, "one line": "schematic", "drawing": "schematic"})
_PANEL = {**_naming(PANEL_WORDS), "all": _any("all", "every", "everything", "panels", "clean")}
_OVERLAY = _naming(OVERLAY_WORDS)
_ZOOM = {
    "in": _any("in", "closer", "nearer", "bigger", "larger", "enlarge", "magnify"),
    "out": _any("out", "back", "away", "further", "smaller", "wider", "overview"),
    "fit": _any("fit", "whole", "entire", "everything", "all", "full", "complete", "overview"),
}
# What is said for the other actions. "I need a transformer behind the breaker" does not say to select the breaker.
_SAID = {
    "select_elements": _any("select", "pick", "mark", "highlight", "choose", "tag", "grab"),
    "clear_selection": _any("deselect", "unselect", "clear", "nothing", "selection", "drop"),
    "zoom_to_element": _any(
        "zoom", "go", "take", "focus", "find", "where", "show", "see", "look", "closer", "cent(?:er|re)", "bring", "jump",
        "locate", "frame", "move", "navigate", "point",
    ),
    "open_properties": _any(
        "propert(?:y|ies)", "detail", "setting", "info", "information", "data", "spec", "specification", "rating",
        "attribute", "parameter",
    ),
    "clear_overlay": _any("overlay", "colou?r", "result", "stud(?:y|ies)", "shading", "heat"),
}  # fmt: skip
# These are shown in the side panel, which opens and closes with them.
_DRAWER = {"hierarchy": "drawer", "layers": "drawer", "properties": "drawer"}
_NUMBER = re.compile(r"(?<![a-z\d])\d+(?:[.,]\d+)*|[a-z]+", re.I)  # the 2 of "mm2" is none
_LONGEST_NUMBER = 6  # words: "one hundred and twenty five"
_LONGEST_NAME = 16  # words: a feeder's code, spelled out
_TWO = re.compile(r"\b(?:both|pair|couple)\b", re.I)
_SIZE = re.compile(rf"\d[\d,]*(?:\.\d+)?\s*(?:{UNIT_WORDS}|m)\b", re.I)
# The arguments of a call that hold a size or a number that was said, and those that hold a name.
_NUMBERS_IN = ("rating", "rating_kva", "rating_a", "energy", "length", "value", "percent", "level", "count")
_NAMES_IN = ("id", "label", "name", "feeder")


def view_only(decision: VoiceDecision, screen: ScreenContext) -> bool:
    """A decision that only changes what is shown: the one kind that may be applied before the transcript.

    Opening the feeder that is already on screen is not worth it: the listening model says so when it did not catch
    what was asked ("show the entire feeder"), so that waits for the transcript."""
    if any(
        a.get("type") == "focus_feeder" and a.get("feeder") == screen.active_feeder for a in decision.actions
    ):
        return False
    if decision.ask is not None:  # what it asks is answered later: that needs the transcript's decision
        return False
    types = [a.get("type") for a in decision.actions]
    return decision.kind == "ui" and bool(types) and all(t in VIEW_ONLY_ACTION_TYPES for t in types)


def borne_out(applied: VoiceDecision, heard: str) -> bool:
    """Whether the words say what was done: every panel, view, number and kind of action has a word for it. A feeder's name
    is not checked, since Whisper spells it as it likes."""
    return all(_said(action, heard) for action in applied.actions)


def _said(action: dict[str, Any], heard: str) -> bool:
    kind, view, zoom = action.get("type"), action.get("view"), action.get("zoom")
    if kind in ("set_view", "focus_feeder"):
        return view is None or bool(_VIEW[view].search(heard))
    if kind in ("open_panel", "close_panel"):
        return bool(_PANEL[action["panel"]].search(heard))
    if kind == "show_overlay":
        words = _OVERLAY.get(str(action.get("overlay")))
        return bool(words and words.search(heard)) or bool(_SAID["clear_overlay"].search(heard))
    if kind == "zoom":
        return bool(_ZOOM[zoom].search(heard)) if zoom in _ZOOM else zoom in _numbers(heard)
    return kind not in _SAID or bool(_SAID[kind].search(heard))


def _numbers(heard: str) -> set[float]:
    """The numbers in the words, as digits or spelled out."""
    words = _NUMBER.findall(heard.lower())
    found: set[float] = set()
    for i, word in enumerate(words):
        if word[0].isdigit():
            found.add(float(word.replace(",", "")))
            continue
        for j in range(i + 1, min(len(words), i + _LONGEST_NUMBER) + 1):
            if (n := parse_number(" ".join(words[i:j]))) is not None:
                found.add(float(n))
    return found


def ran_together(calls: Sequence[ToolCall], theirs: Sequence[ToolCall], heard: str) -> bool:
    """Whether ``theirs``, of the model that listened, are ``calls`` with a number of the words in two parts: "320 kVA loads" are
    three of 20 kVA, and "TR 7-2" is TR 7 and a two. Not when the words speak of one thing ("a 320 kVA load")."""
    if [c.name for c in calls] != [c.name for c in theirs]:
        return False
    ours, parts = _named(calls), _named(theirs)
    joined = [n for n in ours if n not in parts]
    return bool(joined) and all(
        any(a + b == n for a in parts for b in parts)
        and not re.search(rf"\b(?:an?|one)\s+{n}\b", heard, re.I)
        for n in joined
    )


def _named(calls: Sequence[ToolCall]) -> list[str]:
    """The names and the numbers in the calls, in letters and digits alone."""
    found: list[str] = []
    for name, value in _arguments(calls):
        if name in _NAMES_IN:
            found.append(_letters(value))
        elif name in _NUMBERS_IN:
            found += [f"{n:g}" for n in _numbers(value)]
    return found


def heard_otherwise(calls: Sequence[ToolCall], heard: str, shown: str = "") -> bool:
    """Whether the model that listened caught a number, a size or a name that is not in the words, so that one of the two
    misheard: "three 20 kVA loads" may be written "320 kVA loads". A name or a size in ``shown``, what the model was told
    of the screen, may come from there."""
    numbers, sizes = _numbers(heard) | ({2.0} if _TWO.search(heard) else set()), _sizes(heard)
    names, on_screen = _names_in(heard) | _names_in(shown), _sizes(shown)
    stores = any(c.arguments.get("kind") == "battery" for c in calls)
    for name, value in _arguments(calls):
        if name in _NAMES_IN and (key := _letters(value)) and not {key, f"{key}s"} & names:
            return True
        theirs = _sizes(value)
        if name not in _NUMBERS_IN or value == "1" or (theirs and theirs <= on_screen):
            continue
        if _numbers(value) - numbers:
            return True
        for amount, unit in theirs:
            said = {u for a, u in sizes if a == amount}
            if not said or unit in said or unit == "kVA":  # it says "kVA" of everything
                continue
            if stores or not {unit, *said} <= {"kW", "kWh"}:  # which of these two only matters for a battery
                return True
    return False


def _arguments(calls: Sequence[ToolCall]) -> Iterator[tuple[str, str]]:
    """Every argument of the calls and of the targets in them, as text; the value of a new name as a name."""
    for call in calls:
        for name, value in call.arguments.items():
            if isinstance(value, dict):
                yield from ((k, str(v)) for k, v in value.items())
            elif name == "value" and call.arguments.get("property") == "name":
                yield "name", str(value)
            else:
                yield name, str(value)


def _sizes(text: str) -> set[tuple[float, str | None]]:
    return {size for said in _SIZE.findall(text) if (size := quantity(said)) is not None}


def _letters(text: str) -> str:
    """A name as its letters and digits; "FEEDER ONE" is "feeder 1"."""
    return "".join(_words(text))


def _names_in(text: str) -> set[str]:
    """Everything in the text that may be a name: "hill top 310" has Hilltop 310, but "as three" has no S3."""
    words = _words(text)
    ends = ((i, j) for i in range(len(words)) for j in range(i + 1, min(len(words), i + _LONGEST_NAME) + 1))
    return {"".join(words[i:j]) for i, j in ends}


def _words(text: str) -> list[str]:
    return words_to_digits(re.findall(r"[a-z]+|\d+", text.lower()))


def beyond(decision: VoiceDecision, applied: VoiceDecision, screen: ScreenContext) -> VoiceDecision:
    """``decision`` for a browser that has carried out ``applied`` already: without what is done, after taking back what
    should not have been done, so that it ends where the words lead from ``screen``, on which they were said. A map that
    was moved stays where it is."""
    left, back = list(decision.actions), []
    for action in reversed(applied.actions):
        if action in left:
            left.remove(action)
        else:
            back += _taken_back(action, left, screen)
    actions = [*back, *left]
    if decision.kind == "ui" and not actions:
        return decision.model_copy(update={"applied": True})
    kind = "ui" if decision.kind == "none" and actions else decision.kind
    return decision.model_copy(update={"actions": actions, "kind": kind})


def _taken_back(
    action: dict[str, Any], left: list[dict[str, Any]], screen: ScreenContext
) -> list[dict[str, Any]]:
    """The actions that undo one; none where what is still to do (``left``) replaces it anyway, or nothing can."""
    kind, to_do = action.get("type"), {a.get("type") for a in left}
    if kind == "set_view":
        return [] if any(a.get("view") for a in left) else _view(screen)
    if kind == "focus_feeder":
        right = next((a for a in left if a.get("type") == kind), None)
        if right is None:
            here = screen.active_feeder
            view = _view(screen) if action.get("view") else []
            return [{"type": kind, "feeder": here}, *view] if here else []
        if right.get("feeder") == action.get("feeder") and right.get("view") is None:
            left.remove(right)  # the right feeder, in a view nobody asked for
            return _view(screen)
        return []
    if kind in ("open_panel", "close_panel"):
        panel, before = _DRAWER.get(str(action["panel"]), str(action["panel"])), _open_panels(screen.panels)
        if kind == "open_panel":
            return [{"type": "close_panel", "panel": panel}] if before.get(panel) is False else []
        shut = [p for p, was_open in before.items() if was_open and panel in (p, "all")]
        return [{"type": "open_panel", "panel": p} for p in shut]
    if kind == "zoom":
        other = {"in": "out", "out": "in"}.get(str(action.get("zoom")))
        return [{"type": "zoom", "zoom": other}] if other else []
    if kind in ("select_elements", "clear_selection", "open_properties"):
        shows = {"select_elements", "clear_selection", "open_properties", "network_changed", "focus_feeder"}
        if to_do & shows:
            return []
        selected = [item.ref() for item in screen.selection]
        return [{"type": "select_elements", "ids": selected}] if selected else [{"type": "clear_selection"}]
    if kind in ("show_overlay", "clear_overlay"):
        if to_do & {"show_overlay", "clear_overlay", "focus_feeder"}:
            return []
        if screen.overlay is not None and screen.overlay.study_id:
            shown = {"study_id": screen.overlay.study_id, "overlay": screen.overlay.name}
            return [{"type": "show_overlay", **shown}]
        return [{"type": "clear_overlay"}] if kind == "show_overlay" else []
    return []


def _view(screen: ScreenContext) -> list[dict[str, Any]]:
    return [{"type": "set_view", "view": screen.view}] if screen.view in VIEWS else []


def _open_panels(panels: Panels | None) -> dict[str, bool]:
    """Which panels were open, as far as the browser says so. The findings are gone once their panel is closed."""
    if panels is None:
        return {}
    shown = {
        "chat": panels.chat,
        "drawer": panels.drawer,
        "search": panels.search,
        "map_toolbar": panels.map_toolbar,
    }
    return {panel: is_open for panel, is_open in shown.items() if is_open is not None}
