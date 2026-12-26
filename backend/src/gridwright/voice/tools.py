"""The voice agent's tools (docs/voice-agent.md section 6) and how their calls become a plan of UI actions.

V4.2 has the view tools, the talk tools and the hand-off: everything that only changes what the user sees, plus
``plan_network`` for planning work, which goes to the chat turn (steps, approvals, undo) as today. Drawing and
editing tools come with V4.3.

Every argument is checked before anything happens, with the same resolvers as the catalogue (feeders strictly,
panels, overlays, zoom ranges) and with :mod:`gridwright.voice.selectors` for elements: an unknown or ambiguous
name never becomes an action. A tool that cannot be carried out leaves a short ``problem`` (said to the user) or,
for an ambiguous element, a ``question``.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from gridwright.core.logging import get_logger
from gridwright.llm.gateway import ToolCall
from gridwright.voice.actions import PANELS, ZOOM_STEPS
from gridwright.voice.context import ScreenItem
from gridwright.voice.selectors import KINDS, Element, Resolution, Target, parse_target, resolve
from gridwright.voice.slots import (
    OVERLAY_NAMES,
    PANEL_NAMES,
    RESOLVERS,
    ZOOM_LEVEL_RANGE,
    ZOOM_PERCENT_RANGE,
    SlotEnv,
    parse_number,
)

log = get_logger(__name__)
MAX_CALLS = 8  # tool calls carried out per reply
VIEWS = {"map": "geo", "geo": "geo", "schematic": "schematic", "sld": "schematic"}
VIEW_NAMES = {"geo": "Map view", "schematic": "Schematic view"}
ZOOM_SAY = {"in": "Zoomed in", "out": "Zoomed out", "fit": "Zoomed to fit"}
TEXT_MAX = 600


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


TARGET: dict[str, Any] = {
    "type": "object",
    "description": (
        "The element, described with what the user said: an id if one was said, else kind, rating or label. "
        "The app finds it. which='selected' is only for 'it', 'its', 'this one', 'that one'."
    ),
    "properties": {
        "id": {"type": "string", "description": "an id that was said, e.g. TR-7 or BRK-1"},
        "kind": {"type": "string", "enum": list(KINDS)},
        "rating_kva": {"type": "number", "description": "a rating said in kVA"},
        "rating_a": {"type": "number", "description": "a rating said in amperes"},
        "label": {"type": "string", "description": "a place or name said for it, e.g. school road"},
        "ordinal": {"type": "integer", "description": "1 = the first, 2 = the second, -1 = the last"},
        "all": {"type": "boolean", "description": "true for all, every, each"},
        "which": {"type": "string", "enum": ["selected"], "description": "only for it / its / this one"},
    },
}
PANEL_ENUM = list(PANELS)
OVERLAYS = ("voltage", "loading", "losses", "hosting capacity", "fault current", "unbalance", "harmonics")

TOOLS: list[dict[str, Any]] = [
    _fn(
        "plan_network",
        "Everything that is work on the network rather than on the screen: add, draw, put, connect, change, set, "
        "rename, delete or switch equipment; check or validate; run a study or a what-if; and any question about the "
        "network itself (how much, how many, what happens if). Pass the request as one clear instruction with the "
        "ids and numbers that were said and the feeder on screen.",
        {"request": {"type": "string"}},
        ["request"],
    ),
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
        "Go to one element: move the view to it and get close to it.",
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
    _fn(
        "open_panel",
        "Open or show a panel: chat (the assistant, the chatbot), drawer (the side panel), hierarchy, layers, search, "
        "findings (the list of problems found), properties, map_toolbar (the toolbar).",
        {"panel": {"type": "string", "enum": PANEL_ENUM}},
        ["panel"],
    ),
    _fn(
        "close_panel",
        "Close or hide a panel, by the same names; 'all' for everything.",
        {"panel": {"type": "string", "enum": [*PANEL_ENUM, "all"]}},
        ["panel"],
    ),
    _fn(
        "show_overlay",
        "Colour the map by results a study has already computed. To compute something, use plan_network.",
        {"overlay": {"type": "string", "enum": list(OVERLAYS)}},
        ["overlay"],
    ),
    _fn("clear_overlay", "Take the study's colours or results off the map.", {}),
    _fn(
        "answer",
        "Answer a question about the screen itself: which feeder, which view, what is selected.",
        {"text": {"type": "string"}},
        ["text"],
    ),
    _fn(
        "ask_user",
        "Ask one short question when you cannot tell what is wanted.",
        {"question": {"type": "string"}},
        ["question"],
    ),
]
TOOLS.append(
    _fn("nothing", "The words are no request: only yes, no, okay, stop, cancel, thanks, or noise.", {})
)
TOOL_NAMES = frozenset(t["function"]["name"] for t in TOOLS)
_COMMAND_WORDS = re.compile(
    r"^(?:please|load|open|show|bring up|go to|switch to|take me to|the|feeder)\s+", re.I
)
_NUMBER_RUN = re.compile(
    r"\b(?:(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|"
    r"seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|and)\b[\s-]*)+",
    re.I,
)


def _feeder_wordings(said: str) -> list[str]:
    """The feeder as the model passed it, then without a command word it kept ("load Ashbrook ..."), then with spoken
    numbers as digits ("eight thousand two hundred and sixty one"). Each goes through the strict resolver."""
    if not said:
        return []
    bare = said
    while (shorter := _COMMAND_WORDS.sub("", bare)) != bare:
        bare = shorter

    def digits(match: re.Match[str]) -> str:
        value = parse_number(match.group(0))
        return match.group(0) if value is None else f"{value} "

    return list(dict.fromkeys([said, bare, _NUMBER_RUN.sub(digits, bare).strip()]))


def _panel(raw: str, env: SlotEnv) -> str | None:
    """A panel the model named: one of the enum's ids as it is (map_toolbar), else a spoken word ("the toolbar")."""
    word = raw.strip().lower()
    if word in PANELS:
        return word
    return "drawer" if word in ("side panel", "the side panel") else RESOLVERS["panel"](word, env)


@dataclass
class Plan:
    """What the checked tool calls of one reply amount to."""

    actions: list[dict[str, Any]] = field(default_factory=list)
    says: list[str] = field(default_factory=list)  # one confirmation per action ("Zoomed in")
    chat_text: str | None = None  # planning work for the chat turn (after the actions)
    answer: str | None = None
    question: str | None = None
    problems: list[str] = field(default_factory=list)
    no_request: bool = False  # the words were no request at all (a bare "yes", noise)
    tools: list[str] = field(default_factory=list)  # the tools called, in order (log, recent turns)

    @property
    def empty(self) -> bool:
        return not (self.actions or self.chat_text or self.answer or self.question or self.problems)


Elements = Callable[[str | None], Awaitable[list[Element]]]  # a feeder's elements


class ToolBox:
    """Carries out one reply's tool calls on the screen they were made for.

    The calls of one reply build on each other, as the sentence does: ``self.screen`` follows them, so in "select the
    breaker and open its properties" *its* is the breaker, and in "open feeder X and select the breaker" the breaker
    is looked up on X. A feeder that is not found ends the reply: what follows was meant for that feeder."""

    def __init__(
        self, env: SlotEnv, elements: Elements, last_added: Sequence[str] = (), heard: str | None = None
    ) -> None:
        self.env = env
        self.heard = (heard or "").lower()  # Whisper's text, when the call had it
        self.screen = env.context
        self._elements = elements
        self._loaded: list[Element] | None = None
        self._stopped = False  # a feeder was not found: the rest of the reply is not carried out
        self.last_added = list(last_added)

    async def run(self, calls: Sequence[ToolCall]) -> Plan:
        plan = Plan()
        for call in calls[:MAX_CALLS]:
            plan.tools.append(call.name)
            handler = getattr(self, f"_t_{call.name}", None) if call.name in TOOL_NAMES else None
            if handler is None:
                log.warning("voice agent called an unknown tool", tool=call.name)
                continue
            args = call.arguments if isinstance(call.arguments, dict) else {}
            try:
                await handler(plan, args)
            except (TypeError, ValueError, KeyError) as exc:  # arguments of the wrong shape: skip this call
                log.warning("voice agent tool arguments unusable", tool=call.name, error=str(exc)[:200])
            if self._stopped:
                break
        if len(calls) > MAX_CALLS:
            log.warning("voice agent called too many tools", calls=len(calls), kept=MAX_CALLS)
        return plan

    async def _found(self) -> list[Element]:
        if self._loaded is None:
            self._loaded = await self._elements(self.screen.active_feeder)
        return self._loaded

    def _now_selected(self, refs: Sequence[str]) -> None:
        """What the reply selected so far, for a later "it" in the same sentence."""
        items = [ScreenItem(type=ref.split(":", 1)[0], id=ref.split(":", 1)[-1]) for ref in refs]
        self.screen = self.screen.model_copy(update={"selected": None, "selection": items})

    async def _target(self, plan: Plan, raw: Any) -> Resolution | None:
        target = parse_target(raw)
        if target is None:
            plan.problems.append("I did not catch which element you mean")
            return None
        found = await self._found()
        resolution = resolve(target, found, self.screen, self.last_added)
        if not resolution.ok and resolution.missing == "Nothing is selected" and (kind := self._kind_heard()):
            # "open the properties of the breaker" sent as which=selected with nothing selected: the kind the user
            # named, if the words name exactly one
            resolution = resolve(Target(kind=kind), found, self.screen, self.last_added)
        if resolution.question:
            plan.question = plan.question or resolution.question
        elif resolution.missing:
            plan.problems.append(resolution.missing)
        return resolution if resolution.ok else None

    def _kind_heard(self) -> str | None:
        """The one element kind the heard words name ("the breaker"), or None (none, or several)."""
        kinds = {k for k in KINDS if k not in ("node",) and re.search(rf"\b{k}s?\b", self.heard)}
        return kinds.pop() if len(kinds) == 1 else None

    # --- view tools -----------------------------------------------------------------------------------------
    async def _t_set_view(self, plan: Plan, args: dict[str, Any]) -> None:
        view = VIEWS.get(str(args.get("view", "")).lower())
        if view is None:
            plan.problems.append("I can show the map or the schematic")
            return
        plan.actions.append({"type": "set_view", "view": view})
        plan.says.append(VIEW_NAMES[view])
        self.screen = self.screen.model_copy(update={"view": view})

    async def _t_show_feeder(self, plan: Plan, args: dict[str, Any]) -> None:
        said = str(args.get("feeder") or "").strip()
        code = next((c for w in _feeder_wordings(said) if (c := RESOLVERS["feeder"](w, self.env))), None)
        if code is None:
            plan.problems.append(f'I could not find a feeder called "{said}"' if said else "Which feeder?")
            self._stopped = True
            return
        action: dict[str, Any] = {"type": "focus_feeder", "feeder": code}
        view = VIEWS.get(str(args.get("view") or "").lower())
        if view:
            action["view"] = view
        plan.actions.append(action)
        plan.says.append(f"Opening {self.env.feeder_name(code)}")
        update: dict[str, Any] = {"view": view} if view else {}
        if code != self.screen.active_feeder:  # the elements and the selection were the other feeder's
            self._loaded = None
            update |= {"active_feeder": code, "selected": None, "selection": []}
        self.screen = self.screen.model_copy(update=update)

    async def _t_zoom(self, plan: Plan, args: dict[str, Any]) -> None:
        step = args.get("step")
        absolute = args.get("percent") is not None or args.get("level") is not None
        # a value said ("150 percent") beats a step the model added to it
        if isinstance(step, str) and step in ZOOM_STEPS and not absolute:
            plan.actions.append({"type": "zoom", "zoom": step})
            plan.says.append(ZOOM_SAY[step])
            return
        schematic = self.screen.view == "schematic"
        if args.get("percent") is not None:
            value, (low, high), unit = args.get("percent"), ZOOM_PERCENT_RANGE, "percent"
            if not schematic:
                plan.problems.append("On the map the zoom is a level from 0 to 22")
                return
        elif args.get("level") is not None:
            value, (low, high), unit = args.get("level"), ZOOM_LEVEL_RANGE, "level"
            if schematic:
                plan.problems.append("In the schematic the zoom is a percentage from 10 to 800")
                return
        else:
            plan.problems.append("Zoom in, out, to fit, or to a level")
            return
        if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
            plan.problems.append(f"The zoom {unit} must be between {low} and {high}")
            return
        number = int(value) if float(value).is_integer() else value
        plan.actions.append({"type": "zoom", "zoom": number})
        plan.says.append(f"Zoom to {number} percent" if unit == "percent" else f"Zoom to level {number}")

    async def _t_zoom_to(self, plan: Plan, args: dict[str, Any]) -> None:
        resolution = await self._target(plan, args.get("target"))
        if resolution is None:
            return
        ref = resolution.refs[0]
        plan.actions.append({"type": "zoom_to_element", "id": ref})
        plan.says.append(f"Zoomed to {resolution.names.get(ref, ref)}")

    async def _t_select(self, plan: Plan, args: dict[str, Any]) -> None:
        resolution = await self._target(plan, args.get("target"))
        if resolution is None:
            return
        plan.actions.append({"type": "select_elements", "ids": resolution.refs})
        self._now_selected(resolution.refs)
        if len(resolution.refs) == 1:
            plan.says.append(f"Selected {resolution.names.get(resolution.refs[0], resolution.refs[0])}")
        else:
            plan.says.append(f"Selected {len(resolution.refs)} elements")

    async def _t_clear_selection(self, plan: Plan, args: dict[str, Any]) -> None:
        plan.actions.append({"type": "clear_selection"})
        self._now_selected([])
        plan.says.append("Selection cleared")

    async def _t_show_properties(self, plan: Plan, args: dict[str, Any]) -> None:
        resolution = await self._target(plan, args.get("target"))
        if resolution is None:
            return
        ref = resolution.refs[0]
        plan.actions.append({"type": "open_properties", "id": ref})
        plan.says.append(f"Properties of {resolution.names.get(ref, ref)}")

    async def _t_open_panel(self, plan: Plan, args: dict[str, Any]) -> None:
        panel = _panel(str(args.get("panel") or ""), self.env)
        if panel is None:
            plan.problems.append("I don't know that panel")
            return
        if panel == "properties" and args.get("target") is not None:
            await self._t_show_properties(plan, args)
            return
        plan.actions.append({"type": "open_panel", "panel": panel})
        plan.says.append(f"Opened {PANEL_NAMES.get(panel, panel)}")

    async def _t_close_panel(self, plan: Plan, args: dict[str, Any]) -> None:
        raw = str(args.get("panel") or "")
        panel = "all" if raw.lower() == "all" else _panel(raw, self.env)
        if panel is None:
            plan.problems.append("I don't know that panel")
            return
        plan.actions.append({"type": "close_panel", "panel": panel})
        plan.says.append("Closed the panels" if panel == "all" else f"Closed {PANEL_NAMES.get(panel, panel)}")

    async def _t_show_overlay(self, plan: Plan, args: dict[str, Any]) -> None:
        overlay = RESOLVERS["overlay"](str(args.get("overlay") or ""), self.env)
        study = RESOLVERS["study"](None, self.env)
        if overlay is None:
            plan.problems.append("I can show voltage, loading, losses, hosting capacity or violations")
            return
        if study is None:
            plan.problems.append("There are no study results to show yet: run a study first")
            return
        plan.actions.append({"type": "show_overlay", "study_id": study, "overlay": overlay})
        plan.says.append(f"Showing {OVERLAY_NAMES.get(overlay, overlay)}")

    async def _t_clear_overlay(self, plan: Plan, args: dict[str, Any]) -> None:
        plan.actions.append({"type": "clear_overlay"})
        plan.says.append("Overlay cleared")

    # --- talk and hand-off ----------------------------------------------------------------------------------
    async def _t_answer(self, plan: Plan, args: dict[str, Any]) -> None:
        text = str(args.get("text") or "").strip()
        if text:
            plan.answer = text[:TEXT_MAX]

    async def _t_nothing(self, plan: Plan, args: dict[str, Any]) -> None:
        plan.no_request = True

    async def _t_ask_user(self, plan: Plan, args: dict[str, Any]) -> None:
        question = str(args.get("question") or "").strip()
        if question:
            plan.question = plan.question or question[:TEXT_MAX]

    async def _t_plan_network(self, plan: Plan, args: dict[str, Any]) -> None:
        request = str(args.get("request") or "").strip()
        if request:
            plan.chat_text = request[:2000]
