"""Carrying out the voice agent's tool calls (docs/voice-agent.md sections 6 to 8): the calls of one reply become a
:class:`Plan`, and those of the replies after a lookup are added to it.

Every argument is checked before anything happens, with the same resolvers as the catalogue (feeders strictly, panels,
overlays, zoom ranges) and with :mod:`gridwright.voice.selectors` for elements: an unknown or ambiguous name never becomes
an action. What cannot be carried out leaves a short ``problem`` (said to the user); what lacks one thing leaves a
``question`` and the call that waits for its answer.

View tools become UI actions. ``find`` gives the model facts (:mod:`gridwright.voice.facts`), ``look`` asks for a picture of
the screen. Drawing tools are tried out on a copy of the feeder (:mod:`gridwright.voice.drawing.draft`);
nothing is stored here, the runtime applies the draft. ``plan_network`` hands over to the chat turn.

The camera goes on only for words that name it, or once the user has said yes; what needs it while it is off asks that.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from gridwright.core.logging import get_logger
from gridwright.llm.gateway import ToolCall
from gridwright.voice.actions import PANELS, ZOOM_STEPS
from gridwright.voice.context import ScreenContext
from gridwright.voice.drawing.amounts import numbers
from gridwright.voice.drawing.draft import Draft, as_written
from gridwright.voice.drawing.errors import DrawError, QuestionError
from gridwright.voice.drawing.state import Pending, Undone, Waiting
from gridwright.voice.drawing.wording import as_said
from gridwright.voice.facts import Fact, Facts
from gridwright.voice.models import Asks, ControlName, LookAt, VoiceDecision
from gridwright.voice.selectors import (
    KIND_WORDS,
    KINDS,
    Drawn,
    Element,
    Resolution,
    Target,
    called,
    feeder_wide,
    parse_target,
    resolve,
    short,
    with_selected,
)
from gridwright.voice.slots import (
    CAMERA_NAMED,
    OVERLAY_NAMES,
    PANEL_NAMES,
    RESOLVERS,
    ZOOM_LEVEL_RANGE,
    ZOOM_PERCENT_RANGE,
    SlotEnv,
    letters,
    names_in,
    parse_number,
)
from gridwright.voice.tools import DRAW_TOOL_NAMES, TOOL_NAMES

log = get_logger(__name__)
MAX_CALLS = 8  # tool calls carried out per reply
VIEWS = {"map": "geo", "geo": "geo", "schematic": "schematic", "sld": "schematic"}
VIEW_NAMES = {"geo": "Map view", "schematic": "Schematic view"}
ZOOM_SAY = {"in": "Zoomed in", "out": "Zoomed out", "fit": "Zoomed to fit"}
TEXT_MAX = 600
LOOK_MAX = 200
NO_PICTURE: Fact = {
    "problem": "The model that reads pictures does not answer now. Nothing is wrong with the screen",
    "do": "Answer what you know without it. For the rest say that you cannot look at the screen now, without advice",
}
SOURCES: dict[str, LookAt] = {"camera": "camera", "clip": "clip"}
# What is held up to the camera, and what is shown to it by moving.
_HELD_UP = re.compile(
    r"\b(?:(?:name ?)?plate|sticker|paper|sheet|page|holding|show(?:ing)? you|my hand)\b", re.I
)
_TRACED = re.compile(r"\b(?:trac(?:e|es|ing)|my finger|pointing along|following along)\b", re.I)
NO_CAMERA = "I have no camera to look through here"
TURN_IT_ON = "That needs the camera. Turn it on?"  # no "off" in it: "yes, turn it off" must not be a yes
NOT_SEEN = "I can't look at the camera's picture right now. Try again in a minute"
KV_MAX = 800.0
# What is asked of the app's own voice -> the control that does it, and what the app shows.
REPLIES: dict[str, tuple[ControlName, str]] = {
    "repeat": ("repeat", "Once more"),
    "silent": ("speak_off", 'Replies are silent. Say "talk to me" to hear them'),
    "aloud": ("speak_on", "I answer aloud now"),
}

Elements = Callable[[str | None], Awaitable[list[Element]]]  # a feeder's elements
FactsOf = Callable[[str | None], Awaitable[Facts | None]]  # what is known of a feeder
NewDraft = Callable[[ScreenContext], Awaitable[Draft]]  # a draft of the feeder on that screen
Undo = Callable[
    [ScreenContext, int], Awaitable[Undone]
]  # takes back the last n changes, or reads one back first

_COMMAND_WORDS = re.compile(
    r"^(?:please|load|open|show|bring up|go to|switch to|take me to|the|feeder)\s+", re.I
)
_NUMBER_RUN = re.compile(
    r"\b(?:(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|"
    r"seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|and)\b[\s-]*)+",
    re.I,
)
# Where a sentence goes on to its next step.
_NEXT = re.compile(r"[,;.]|\b(?:and|then|after that|followed by|plus)\b", re.I)
# What stands around a name: "the riverside substation", "feeder called lake road".
_AROUND_NAME = re.compile(
    r"^(?:(?:the|a|as|for|new|feeder|sub[ -]?station|called|named)\s+)+|(?:\s+(?:feeder|(?:sub[ -]?)?station))+$",
    re.I,
)
_VOLTS = re.compile(r"(?<![a-z])(?:v|volts?)\b", re.I)


@dataclass
class Plan:
    """What the checked tool calls of an utterance amount to."""

    actions: list[dict[str, Any]] = field(default_factory=list)
    says: list[str] = field(default_factory=list)  # one confirmation per action ("Zoomed in")
    chat_text: str | None = None  # planning work for the chat turn (after the actions)
    answer: str | None = None
    question: str | None = None
    asks: Asks = "answer"  # what the question wants: an answer, or a yes
    waiting: Waiting | None = None  # the call that goes on when the question is answered
    pending: Pending | None = None  # an undo, or the camera, that needs a "yes" first
    problems: list[str] = field(default_factory=list)
    no_request: bool = False  # the words were no request at all (a bare "yes", noise)
    draft: Draft | None = None  # the edits, for the runtime to apply
    edits_from: tuple[int, int] = (0, 0)  # where the edits begin in ``actions`` and ``says``
    waits: bool = False  # an edit, but nothing may be changed on what was heard: wait for the transcript
    tools: list[str] = field(default_factory=list)  # the tools called, in order (log, recent turns)
    #: the calls of the last reply, each with what the model is told of it
    results: list[tuple[ToolCall, Fact]] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)  # everything looked up so far
    goes_on: bool = False  # the last reply looked something up: the model decides again, with the facts
    look: str | None = None  # what the model wants to see; it decides again with the picture
    control: ControlName | None = None  # for the browser: what its voice is to do
    look_at: LookAt = "screen"

    @property
    def empty(self) -> bool:
        return not (
            self.actions
            or self.chat_text
            or self.answer
            or self.question
            or self.problems
            or self.look
            or self.control
        )


def _unquoted(value: Any) -> Any:
    """The arguments without a second pair of quotes, which a model may put around a word."""
    if isinstance(value, dict):
        return {k: _unquoted(v) for k, v in value.items()}
    if isinstance(value, str) and len(value) > 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


class ToolBox:
    """Carries out one reply's tool calls on the screen they were made for.

    The calls of one reply build on each other, as the sentence does: ``self.screen`` follows them, so in "select the
    breaker and open its properties" *its* is the breaker, and in "open feeder X and select the breaker" the breaker
    is looked up on X. A feeder that is not found ends the reply (what follows was meant for that feeder), and so does a
    question or an edit that cannot be made (the next step would build on it).

    What a reply looks up the model gets back (:attr:`Plan.results`), and it decides again: :meth:`run` with the plan so far.

    ``heard``: the transcript, None while only the audio has been heard: then nothing is looked up. ``new_draft`` and
    ``undo``: how the network is changed; without them an edit waits (:attr:`Plan.waits`), and so does what needs the
    camera. ``on_sight``: the calls come from a picture of the camera. ``facts``: what is known of a feeder. ``sees``:
    whether a picture can be read now."""

    def __init__(
        self,
        env: SlotEnv,
        elements: Elements,
        *,
        heard: str | None = None,
        drawn: Drawn | None = None,
        new_draft: NewDraft | None = None,
        undo: Undo | None = None,
        on_sight: bool = False,
        facts: FactsOf | None = None,
        sees: bool = False,
    ) -> None:
        self.env = env
        self.heard = heard
        self.screen = env.context
        self.drawn = drawn or Drawn()
        self.draft: Draft | None = None
        self._elements = elements
        self._new_draft = new_draft
        self._undo = undo
        self._on_sight = on_sight
        self._facts = facts
        self._sees = sees
        self.found: list[Element] = []  # what the lookups found
        self._given: dict[str, str | None] = {}  # their ids and names -> ref; None: several are called that
        self._ran: list[ToolCall] = []  # the calls of the replies so far
        self._loaded: list[Element] | None = None
        self._stopped = False  # the rest of the reply is not carried out
        self._lost = False  # an element was not found: an edit after it would go to the wrong place
        self._change: dict[str, Any] | None = None  # the action that shows the edits
        self._call: ToolCall
        self._rest: tuple[ToolCall, ...] = ()
        self._edits = 0  # drawing calls in the reply

    async def run(self, calls: Sequence[ToolCall], plan: Plan | None = None) -> Plan:
        """Carry out one reply; with the ``plan`` of the replies before it, what the model does now that it has the facts.

        After a lookup only further ones are carried out: the rest of the reply was decided without the facts."""
        if len(calls) > MAX_CALLS:
            log.warning("voice agent called too many tools", calls=len(calls), kept=MAX_CALLS)
        calls = calls[:MAX_CALLS]
        if plan is None:
            plan, calls = Plan(), as_said(calls, self.heard or "")
        else:
            calls = as_said([self._by_ref(c) for c in calls], self.heard or "")
            calls = [c for c in calls if not self._repeated(c)]
        self._stopped = self._lost = plan.goes_on = False
        plan.results = []
        self._edits = sum(1 for c in calls if c.name in DRAW_TOOL_NAMES)
        for i, call in enumerate(calls):
            if plan.goes_on and call.name != "find":
                continue
            plan.tools.append(call.name)
            self._ran.append(call)
            says, problems, looked_up = len(plan.says), len(plan.problems), len(plan.facts)
            if call.name not in TOOL_NAMES:
                log.warning("voice agent called an unknown tool", tool=call.name)
                continue
            args = _unquoted(call.arguments) if isinstance(call.arguments, dict) else {}
            self._call, self._rest = replace(call, arguments=args), tuple(calls[i + 1 :])
            try:
                if call.name in DRAW_TOOL_NAMES and call.name != "undo":
                    await self._draw(plan, call.name, args)
                else:
                    await getattr(self, f"_t_{call.name}")(plan, args)
            except (TypeError, ValueError, KeyError) as exc:  # arguments of the wrong shape: skip this call
                log.warning("voice agent tool arguments unusable", tool=call.name, error=str(exc)[:200])
            if len(plan.facts) > looked_up:
                result = plan.facts[-1]
            elif len(plan.problems) > problems:
                result = {"problem": plan.problems[-1]}
            else:
                result = {"done": plan.says[-1] if len(plan.says) > says else True}
            plan.results.append((self._call, result))
            if self._stopped:
                break
        return plan

    # --- the replies after a lookup ---------------------------------------------------------------------------
    def _repeated(self, call: ToolCall) -> bool:
        """Whether a later reply only says again what is done: the same call, or another ``add`` of a kind. Doing less than
        was meant can be said again; equipment drawn twice has to be found first."""
        kind = call.arguments.get("kind")
        return any(
            self._by_ref(done).arguments == call.arguments
            or (call.name == "add" and done.arguments.get("kind") == kind)
            for done in self._ran
            if done.name == call.name
        )

    def _by_ref(self, call: ToolCall) -> ToolCall:
        """The elements a later reply names by an id from the facts, named by their ref: nobody said that id, so the words
        have nothing to say about it."""
        args = dict(call.arguments) if isinstance(call.arguments, dict) else {}
        for key in ("target", "at", "from", "to"):
            target = parse_target(args.get(key))
            if target is not None and (ref := self._given.get(letters(target.id or target.label or ""))):
                args[key] = {"ref": ref}
        return replace(call, arguments=args)

    # --- shared -----------------------------------------------------------------------------------------------
    async def _found(self) -> list[Element]:
        if self._loaded is None:
            self._loaded = await self._elements(self.screen.active_feeder)
        return self._loaded

    def _now_selected(self, refs: Sequence[str]) -> None:
        """What the reply is about so far, for a later "it" in the same sentence."""
        self.screen = with_selected(self.screen, refs)
        self.drawn = replace(self.drawn, stale=(), pointed=())

    def _stop(self, plan: Plan, problem: str) -> None:
        plan.problems.append(problem)
        self._stopped = True

    def _wait(self, plan: Plan) -> None:
        plan.waits = self._stopped = True

    def _ask(self, plan: Plan, question: str, missing: str, options: Sequence[str]) -> None:
        plan.question = question
        plan.waiting = Waiting(
            self._call, missing, question, tuple(options), self._rest, self.heard or "", self._on_sight
        )
        self._stopped = True

    async def _target(self, plan: Plan, raw: Any) -> Resolution | None:
        """The elements a view tool is about; None (with a problem or a question) when that is not clear."""
        target = parse_target(raw)
        if target is None:
            plan.problems.append("I did not catch which element you mean")
            self._lost = True
            return None
        if target.all and self.heard is None and self.drawn.last:
            self._wait(plan)  # "both" or "all"? The words say whether the new ones or the feeder's are meant
            return None
        found = await self._found()
        whole = feeder_wide(target, self.heard or "")
        resolution = resolve(target, found, self.screen, self.drawn, whole=whole)
        if not resolution.ok and resolution.missing == "Nothing is selected" and (kind := self._kind_heard()):
            # "open the properties of the breaker" sent as which=selected with nothing selected: the kind the user
            # named, if the words name exactly one
            resolution = resolve(Target(kind=kind), found, self.screen, self.drawn)
        if resolution.question:
            self._ask(plan, resolution.question, "target", resolution.candidates)
        elif resolution.missing:
            plan.problems.append(resolution.missing)
            self._lost = True
        return resolution if resolution.ok else None

    def _kind_heard(self) -> str | None:
        """The one element kind the heard words name ("the breaker"), or None (none, or several)."""
        heard = (self.heard or "").lower()
        kinds = {k for k in KINDS if k not in ("node",) and re.search(rf"\b{k}s?\b", heard)}
        return kinds.pop() if len(kinds) == 1 else None

    # --- drawing ----------------------------------------------------------------------------------------------
    async def _draw(self, plan: Plan, tool: str, args: dict[str, Any]) -> None:
        """One edit, tried out on the draft of the feeder on screen."""
        if self._new_draft is None:
            self._wait(plan)
            return
        feeder = self.screen.active_feeder
        if self._lost:  # said already: "There is no ... on this feeder"
            self._stopped = True
            return
        if not feeder:
            self._stop(plan, "Open a feeder first, then I can draw on it")
            return
        if self.draft is not None and self.draft.feeder != feeder:
            self._stop(plan, "I can draw on one feeder at a time")
            return
        try:
            draft = self.draft = self.draft or await self._new_draft(self.screen)
            draft.screen, before = self.screen, len(draft.ops)
            draft.run(tool, args, self._about(tool, args))
        except QuestionError as exc:
            self._ask(plan, exc.message, exc.missing, exc.options)
            return
        except DrawError as exc:
            self._stop(plan, exc.message)
            return
        plan.draft = draft
        self._changed(plan, feeder, draft.show)
        plan.says += [op.done for op in draft.ops[before:]]
        self._loaded, self.drawn, self.screen = draft.elements(), draft.refs, draft.screen

    def _changed(self, plan: Plan, feeder: str, refs: Sequence[str]) -> None:
        """The action that makes the browser load the feeder again, where the first edit was said."""
        if self._change is None:
            plan.edits_from = (len(plan.actions), len(plan.says))
            self._change = {"type": "network_changed", "feeder": feeder}
            plan.actions.append(self._change)
        self._change["ids"] = list(refs)

    def _about(self, tool: str, args: dict[str, Any]) -> str:
        """The words that belong to one edit: "on each" in "a busbar, then a load on each line" is about the load."""
        heard = self.heard or ""
        if tool != "add" or self._edits == 1:
            return heard
        kind = str(args.get("kind") or "").lower()
        named = re.compile(rf"\b{called(kind)}e?s?\b", re.I)
        parts = [part for part in _NEXT.split(heard) if named.search(part)]
        return parts[0] if len(parts) == 1 else ""

    async def _t_undo(self, plan: Plan, args: dict[str, Any]) -> None:
        if self._undo is None:
            self._wait(plan)
            return
        if self._on_sight or (self.draft is not None and self.draft.changed):
            self._stop(plan, "Say undo by itself")
            return
        said = args.get("steps")
        steps = int(said) if isinstance(said, int | float) and not isinstance(said, bool) else 1
        undone = await self._undo(self.screen, max(1, steps))
        if undone.changed:
            self._changed(plan, self.screen.active_feeder or "", undone.shown)
            self._change = None  # it is done: an edit after it has an action of its own
            plan.says.append(undone.say)
            self._now_selected([])
            self._loaded, self.drawn = None, undone.drawn
        elif undone.pending is not None:
            plan.question, plan.asks, plan.pending = undone.say, "confirm", undone.pending
            self._stopped = True
        else:
            self._stop(plan, undone.say)

    # --- view tools -------------------------------------------------------------------------------------------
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
            self._stop(plan, f'I could not find a feeder called "{said}"' if said else "Which feeder?")
            return
        action: dict[str, Any] = {"type": "focus_feeder", "feeder": code}
        view = VIEWS.get(str(args.get("view") or "").lower())
        if view:
            action["view"] = view
        plan.actions.append(action)
        plan.says.append(f"Opening {self.env.feeder_name(code)}")
        update: dict[str, Any] = {"view": view} if view else {}
        if code != self.screen.active_feeder:  # the elements and the selection were the other feeder's
            self._loaded, self.drawn = None, Drawn()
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
        self._now_selected([ref])
        plan.says.append(f"Zoomed to {resolution.names.get(ref, ref)}")

    async def _t_select(self, plan: Plan, args: dict[str, Any]) -> None:
        resolution = await self._target(plan, args.get("target"))
        if resolution is None:
            return
        refs = resolution.refs
        if (
            plan.tools[-2:-1] == ["select"]
            and plan.actions[-1:]
            and plan.actions[-1]["type"] == "select_elements"
        ):
            # two calls for "the breaker and the fuse": both stay selected
            refs = list(dict.fromkeys([*plan.actions.pop()["ids"], *refs]))
            plan.says.pop()
        plan.actions.append({"type": "select_elements", "ids": refs})
        self._now_selected(refs)
        one = resolution.names.get(refs[0], refs[0])
        plan.says.append(f"Selected {one if len(refs) == 1 else f'{len(refs)} elements'}")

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
        self._now_selected([ref])
        plan.says.append(f"Properties of {resolution.names.get(ref, ref)}")

    async def _t_open_panel(self, plan: Plan, args: dict[str, Any]) -> None:
        panel = _panel(str(args.get("panel") or ""), self.env)
        if panel is None:
            plan.problems.append("I don't know that panel")
            return
        if panel == "properties" and args.get("target") is not None:
            await self._t_show_properties(plan, args)
            return
        if panel == "camera":
            was_on = self.screen.camera == "on"
            if self._camera(plan) and was_on:
                plan.answer = "The camera is on"
            elif plan.pending and plan.pending.decision:
                plan.pending.decision.say = "Camera on. Show me something and ask about it"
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
        if panel in ("camera", "all") and self.screen.camera:
            self.screen = self.screen.model_copy(update={"camera": "off"})
        said = {"all": "Closed the panels", "camera": "Camera off"}
        plan.says.append(said.get(panel) or f"Closed {PANEL_NAMES.get(panel, panel)}")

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

    # --- lookups ----------------------------------------------------------------------------------------------
    async def _t_find(self, plan: Plan, args: dict[str, Any]) -> None:
        if self.heard is None:
            self._stopped = True  # what follows from the facts waits for the transcript, and so do they
            return
        plan.goes_on = True
        facts = await self._facts_here()
        if facts is None:
            plan.facts.append({"found": 0, "note": "No feeder is open"})
            return
        target = parse_target(args.get("target"))
        if target is None:
            plan.facts.append(facts.feeder())
            return
        every = replace(target, all=target.ordinal is None)
        resolution = resolve(every, facts.elements, self.screen, self.drawn, whole=True, limit=None)
        refs = set(resolution.refs)
        found = [e for e in facts.elements if e.ref in refs]
        if found:
            plan.facts.append(facts.of(found))
        else:
            fact: Fact = {
                "found": 0,
                "note": resolution.missing or "There is nothing like that on this feeder",
            }
            if target.kind and (alike := [e for e in facts.elements if e.kind in KIND_WORDS[target.kind]]):
                fact["there_are"], found = facts.of(alike), alike
            plan.facts.append(fact)
        self.found += [e for e in found if e not in self.found]
        for e in found:
            for name in {letters(e.id), letters(short(e.id)), letters(e.label or "")} - {""}:
                self._given[name] = e.ref if self._given.get(name, e.ref) == e.ref else None

    async def _facts_here(self) -> Facts | None:
        """What is known of the feeder on screen, with what this reply has drawn on it."""
        draft = self.draft
        if draft is not None and draft.changed:
            name = self.env.feeder_name(draft.feeder)
            return Facts(draft.editor.network(), draft.picker.library, name=name, nominal_kv=draft.nominal_kv)
        return await self._facts(self.screen.active_feeder) if self._facts is not None else None

    async def _t_look(self, plan: Plan, args: dict[str, Any]) -> None:
        self._stopped = True  # what comes after it needs the picture
        if self.heard is None:
            return
        source = SOURCES.get(str(args.get("source") or self._shown()).strip().lower(), "screen")
        if source != "screen" and self.screen.camera and not self._sees:
            self._stop(plan, NOT_SEEN)
        elif source != "screen" and not self._camera(plan):
            return
        elif self._sees:
            plan.look = str(args.get("question") or self.heard).strip()[:LOOK_MAX]
            plan.look_at = source
        else:
            plan.goes_on = True
            plan.facts.append(NO_PICTURE)

    # --- the camera -------------------------------------------------------------------------------------------
    def _shown(self) -> LookAt:
        """What to look at when the call does not say: the camera when it is on, or named, for what is held up to it."""
        heard = self.heard or ""
        named = CAMERA_NAMED.search(heard)
        if not named and self.screen.camera != "on":
            return "screen"
        return shown(heard) if named or _HELD_UP.search(heard) or _TRACED.search(heard) else "screen"

    def _camera(self, plan: Plan) -> bool:
        """Whether the camera is on, or goes on: at once for words that name it; for any others the user is asked first, and
        what needs it is done after the yes (``plan.pending``). Words that are not sure, or not there yet, wait."""
        turn_on = {"type": "open_panel", "panel": "camera"}
        if self._new_draft is None:
            self._wait(plan)
        elif not self.screen.camera:
            self._stop(plan, NO_CAMERA)
        elif self.screen.camera == "on":
            return True
        elif CAMERA_NAMED.search(self.heard or ""):
            plan.actions.append(turn_on)
            plan.says.append("Camera on")
            self.screen = self.screen.model_copy(update={"camera": "on"})
            return True
        else:
            plan.question, plan.asks = TURN_IT_ON, "confirm"
            done = VoiceDecision(kind="ui", tier=4, actions=[turn_on], say="Camera on")
            plan.pending = Pending(TURN_IT_ON, decision=done)
            self._stopped = True
            return True
        return False

    async def _t_read_sketch(self, plan: Plan, args: dict[str, Any]) -> None:
        if not self._camera(plan):
            return
        action: dict[str, Any] = {"type": "read_sketch"}
        says = "Reading the drawing"
        if name := self._said(args.get("name")):
            action["name"] = name
            says += f' as "{name}"'
        if station := self._said(args.get("substation")):
            code = RESOLVERS["substation"](station, self.env)
            if code is None:
                plan.problems.append(f'I know no substation "{station}", so the feeder has none yet')
            else:
                action["substation"] = code
                says += f" for {self.env.substations.name_of(code)}"
        if (kv := self._kv_said(args.get("voltage"))) is not None:
            action["voltage_kv"] = kv
        if plan.pending and (then := plan.pending.decision):
            then.actions.append(action)
            then.say = f"Camera on · {says}"
            return
        plan.actions.append(action)
        plan.says.append(says)

    def _said(self, value: Any) -> str | None:
        """A name from the call, if it is in the words: a model fills in "New feeder" where nobody named one."""
        whole = " ".join(str(value or "").split())
        bare = _AROUND_NAME.sub("", whole)
        name = whole if letters(bare).isdigit() else bare  # "feeder 5" is called that
        said = letters(name) and letters(name) in names_in(self.heard or "")
        return as_written(name) if said else None

    def _kv_said(self, value: Any) -> float | None:
        said = [n for n in numbers(str(value or "")) if n in numbers(self.heard or "")]
        if len(said) != 1:
            return None
        kv = said[0] / 1000 if _VOLTS.search(str(value)) else said[0]
        return kv if 0 < kv <= KV_MAX else None

    # --- talk and hand-off ------------------------------------------------------------------------------------
    async def _t_answer(self, plan: Plan, args: dict[str, Any]) -> None:
        text = str(args.get("text") or "").strip()
        if text:
            plan.answer = text[:TEXT_MAX]

    async def _t_replies(self, plan: Plan, args: dict[str, Any]) -> None:
        wanted = REPLIES.get(str(args.get("how") or "").strip().lower())
        if wanted is not None:
            plan.control, says = wanted
            plan.says.append(says)

    async def _t_nothing(self, plan: Plan, args: dict[str, Any]) -> None:
        plan.no_request = True

    async def _t_ask_user(self, plan: Plan, args: dict[str, Any]) -> None:
        question = str(args.get("question") or "").strip()
        if question:
            plan.question = question[:TEXT_MAX]
            self._stopped = True

    async def _t_plan_network(self, plan: Plan, args: dict[str, Any]) -> None:
        request = str(args.get("request") or "").strip()
        if request:
            plan.chat_text = request[:2000]


def shown(heard: str) -> LookAt:
    """What of the camera the words are about: its last seconds when something is traced, else what it shows now."""
    return "clip" if _TRACED.search(heard) else "camera"


def _feeder_wordings(said: str) -> list[str]:
    """The feeder as the model passed it, then without a command word it kept ("load Ashbrook ..."), then with spoken
    numbers as digits ("eight thousand two hundred and sixty one"), then with the word "feeder", which it drops where
    that is part of the name ("1" for FEEDER ONE). Each goes through the strict resolver."""
    if not said:
        return []
    bare = said
    while (shorter := _COMMAND_WORDS.sub("", bare)) != bare:
        bare = shorter

    def digits(match: re.Match[str]) -> str:
        value = parse_number(match.group(0))
        return match.group(0) if value is None else f"{value} "

    numbered = _NUMBER_RUN.sub(digits, bare).strip()
    return list(dict.fromkeys([said, bare, numbered, f"feeder {numbered}"]))


def _panel(raw: str, env: SlotEnv) -> str | None:
    """A panel the model named: one of the enum's ids as it is (map_toolbar), else a spoken word ("the toolbar")."""
    word = raw.strip().lower()
    if word in PANELS:
        return word
    return "drawer" if word in ("side panel", "the side panel") else RESOLVERS["panel"](word, env)
