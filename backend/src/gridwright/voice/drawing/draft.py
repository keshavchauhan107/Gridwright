"""The drawing calls of one reply, tried out on a copy of the feeder (docs/voice-agent.md section 8).

The model says *what* to draw. :class:`Draft` decides *where*, :class:`~gridwright.voice.drawing.picker.Picker` *with what*,
and both ask when they cannot know:

* where: the element named, else what the user has selected, else what was drawn last, else a question;
* how many: "two transformers" after two lines are one on each; "a load on each" is one on every one of them;
* existing equipment is changed, switched or removed only after a "yes" (:attr:`Draft.question`); what was drawn by voice
  in the same conversation is changed at once, because "undo" takes it back.

The calls build on each other ("a busbar, then two lines from it"), and a call that stops half-way leaves nothing behind.
Nothing is stored here: the runtime applies :attr:`Draft.commands` as one batch, which is one step to undo.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from collections.abc import Container, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Any

from gridwright.domain.commands import (
    AddDevice,
    AddLoad,
    AddNode,
    AddSection,
    CommandError,
    Editor,
    RemoveDevice,
    RemoveLoad,
    RemoveNode,
    RemoveSection,
    UpdateDevice,
    UpdateNode,
    _Cmd,
)
from gridwright.domain.enums import DeviceLocation, DeviceType, EquipmentType, Phase, SwitchState
from gridwright.domain.equipment import Equipment
from gridwright.domain.geometry import haversine_m
from gridwright.domain.graph import NetworkGraph
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section
from gridwright.domain.properties import SETTINGS_KEY, PropertyDef, properties_of
from gridwright.geo.polyline import bearing, offset
from gridwright.voice.context import ScreenContext
from gridwright.voice.drawing.amounts import listed, number, plural, quantity, rated_in
from gridwright.voice.drawing.errors import DrawError, QuestionError
from gridwright.voice.drawing.picker import DEVICE_OF, Picker, Want, in_unit, kind_name, phases_for, size_text
from gridwright.voice.drawing.state import DrawState
from gridwright.voice.drawing.topology import Topology
from gridwright.voice.selectors import (
    KIND_WORDS,
    Drawn,
    Element,
    Target,
    current,
    elements,
    feeder_wide,
    parse_target,
    resolve,
    short,
    with_selected,
)

DRAW_KINDS: tuple[str, ...] = ("busbar", *DEVICE_OF)
MAX_ELEMENTS = 20  # elements one call may add, change, switch or remove
CONFIRM_SPOTS = 3  # adding to more existing elements than this at once is read back
STUB_M = 10.0  # equipment on a short section of its own is drawn this far from its node on the map
JUMPER_M = 5.0  # a busbar likewise
LINE_M = 100.0  # a line's length when none was said and the feeder has none to go by
#: Ids of new equipment, as the feeder builder numbers them (gridwright.design.builder).
_PREFIX = {
    DeviceType.BREAKER: "CB",
    DeviceType.SWITCH: "SW",
    DeviceType.FUSE: "FU",
    DeviceType.TRANSFORMER: "DT",
    DeviceType.SPOT_LOAD: "LD",
    DeviceType.RECLOSER: "RC",
    DeviceType.SECTIONALIZER: "SC",
    DeviceType.SHUNT_CAPACITOR: "CP",
    DeviceType.REGULATOR: "RG",
    DeviceType.PV: "PV",
    DeviceType.BESS: "BESS",
    DeviceType.GENERATOR: "GEN",
}
_SHUNTS = frozenset(
    {
        DeviceType.SHUNT_CAPACITOR,
        DeviceType.SPOT_LOAD,
        DeviceType.PV,
        DeviceType.BESS,
        DeviceType.GENERATOR,
    }
)
_WAYS = {
    "north": 0.0, "up": 0.0, "north-east": 45.0, "northeast": 45.0, "east": 90.0, "right": 90.0,
    "south-east": 135.0, "southeast": 135.0, "south": 180.0, "down": 180.0, "south-west": 225.0,
    "southwest": 225.0, "west": 270.0, "left": 270.0, "north-west": 315.0, "northwest": 315.0,
}  # fmt: skip
_TURNED = {"vertical": "vertical", "upright": "vertical", "horizontal": "horizontal", "flat": "horizontal"}
_TURN = re.compile(r"\b(vertical|upright|horizontal)", re.I)
_SMALL_WORDS = frozenset({"a", "and", "at", "by", "for", "in", "of", "on", "the", "to"})  # inside a name
_STATES = {
    "open": SwitchState.OPEN, "opened": SwitchState.OPEN, "off": SwitchState.OPEN,
    "close": SwitchState.CLOSED, "closed": SwitchState.CLOSED, "on": SwitchState.CLOSED,
}  # fmt: skip
# What a property may be called; anything else is looked up among the device's settings.
_PROPERTIES: dict[str, str] = {
    word: name
    for name, words in {
        "rating": "rating size capacity power kva mva amps amperes kw kvar load demand ampacity current",
        "length": "length distance",
        "name": "name label title",
        "state": "state status",
        "type": "type model equipment conductor wire",
        "orientation": "orientation rotation layout direction",
    }.items()
    for word in words.split()
} | {
    "rated power": "rating",
    "power rating": "rating",
    "rated current": "rating",
    "current rating": "rating",
    "conductor type": "type",
    "cable type": "type",
    "conductor size": "type",
    "switch state": "state",
    "line length": "length",
}

_COUNT = r"(?:two|three|four|five|six|seven|eight|nine|ten|\d+)"
_EACH = r"(?:each|both|every|all)"
_AT = r"(?:on|to|at|from|for|of|onto|after|behind|before|in)"
_PLACE_EACH = re.compile(rf"\b{_AT}\s+(?:the\s+ends?\s+of\s+)?{_EACH}\b|\bone\s+each\b", re.I)
_SIZE_EACH = re.compile(r"\b(?:kva|mva|amps?|amperes?|kw|mw|kvar|met(?:re|er)s?|m|km)\s+each\b", re.I)
_ONE_EACH = re.compile(rf"\b(?:one|1|a|an)\b(?:\s+\w+){{0,2}}\s+(?:{_AT}\s+)?{_EACH}\b", re.I)
_MANY_EACH = re.compile(rf"\b{_COUNT}\b[^,;]*\b{_AT}\s+(?:the\s+ends?\s+of\s+)?{_EACH}\b", re.I)
# Where something goes, in words: "at the breaker", "behind the school road transformer", "extend S3", "on it".
_TO = r"\b(?:at|on|onto|to|from|after|before|behind|below|under|near|beside)\s+"
_ANY_KIND = "|".join(KIND_WORDS)
_AT_KIND = re.compile(rf"{_TO}the\s+({_ANY_KIND})\b", re.I)
_AT_NAME = (
    rf"(?:{_TO}|\b(?:extend|continue|lengthen)\s+)(?:(?:the|far|end|start|beginning|of|{_ANY_KIND})\s+)*"
)
_AT_IT = re.compile(rf"{_TO}(?:it|this|that|these|those|them|each|every|both|all)\b|\b(?:here|there)\b", re.I)
_BEYOND = re.compile(r"\b(?:after|beyond|downstream|behind|secondary|low voltage|lv)\b", re.I)
_AT_START = re.compile(r"\b(?:start|beginning|before|head|front)\b", re.I)
_AT_END = re.compile(r"\b(?:end|after|beyond|far)\b", re.I)


@dataclass(frozen=True)
class Op:
    """One thing the draft did, in words: ("Added", "Add", "transformer DT1, 75 kVA, at BUS 1")."""

    did: str
    do: str
    what: str
    note: str = ""  # why this equipment, when the user did not say
    confirm: bool = False
    warning: str = ""  # something the user should know before saying yes

    @property
    def done(self) -> str:
        return f"{self.did} {self.what}{f' ({self.note})' if self.note else ''}"


@dataclass(frozen=True)
class Spot:
    """A place equipment is added at."""

    node: str
    name: str
    line: str | None = None  # the section of the line that ends there: switchgear can go on it
    home: str | None = None  # the section of the element that was named
    implied: bool = False  # nobody named the place: drawing goes on where it stopped


@dataclass(frozen=True)
class _Made:
    """One new element."""

    ref: str
    at: str  # the name of its place
    detail: str = ""  # its size or length
    notes: tuple[str, ...] = ()
    warning: str = ""


class Draft:
    def __init__(
        self,
        net: FeederNetwork,
        picker: Picker,
        state: DrawState,
        screen: ScreenContext,
        *,
        nominal_kv: float | None = None,
        confirm_changes: bool = True,
        on_sight: bool = False,
    ) -> None:
        """``on_sight``: it is drawn from a picture, so all of it is read back."""
        self.on_sight = on_sight
        self.feeder = net.feeder_code
        self.editor = Editor(net)
        self.picker = picker
        self.nominal_kv = nominal_kv
        self.confirm_changes = confirm_changes
        self.screen = screen  # the selection follows what is drawn, so "it" means the new element
        self.drawn: set[str] = {r for r in state.drawn if self._exists(r)}
        self.last: tuple[str, ...] = tuple(r for r in state.last if self._exists(r))
        self._before = state.refs()  # what "it" was, until something is drawn here
        self.commands: list[_Cmd] = []
        self.ops: list[Op] = []
        #: busbar node -> "vertical", "horizontal", or None: as the layout has it
        self.bars: dict[str, str | None] = {}
        self.show: list[str] = []  # refs of what the last call drew or changed
        self.added = False
        self._undo: list[list[_Cmd]] = []
        self._net: Topology | None = None
        self._elements: list[Element] | None = None
        self._taken: set[str] | None = None  # names in use, so that no new "DT1" is called like an old one
        self._numbers: dict[str, int] = {}
        #: elements, refs and screen before the first of several removals in a row: all of them name what was there then
        self._before_removing: tuple[list[Element], Drawn, ScreenContext] | None = None

    # ------------------------------------------------------------------ results
    @property
    def changed(self) -> bool:
        return bool(self.commands or self.bars)

    @property
    def question(self) -> str | None:
        """What to read back before any of it is carried out; None when nothing needs a "yes"."""
        if not self.ops or not (self.on_sight or any(op.confirm for op in self.ops)):
            return None
        warnings = [f"{w}." for w in dict.fromkeys(op.warning for op in self.ops) if w]
        text = f"{self.ops[0].do} {self.ops[0].what}"
        for last, op in pairwise(
            self.ops
        ):  # "Remove line S5 and line S6?", "Open the switch and close the breaker?"
            text += (
                f" and {op.what}" if op.do == last.do else f" and {op.do[:1].lower()}{op.do[1:]} {op.what}"
            )
        return " ".join([*warnings, f"{text}{' anyway' if warnings else ''}?"])

    @property
    def did(self) -> str:
        """What the draft does, for the history: "added 2 lines, 200 m each, from BUS 1: S2 and S3"."""
        return "; ".join(f"{op.did.lower()} {op.what}" for op in self.ops)

    @property
    def refs(self) -> Drawn:
        return Drawn(self.last, frozenset(self.drawn), self._before.stale, self._before.pointed)

    def elements(self) -> list[Element]:
        if self._elements is None:
            self._elements = elements(self.editor.network(), self.picker.library)
        return self._elements

    def run(self, tool: str, args: dict[str, Any], heard: str = "") -> None:
        """Carry out one call on the copy; when it cannot be, the copy is as it was before the call."""
        call = {
            "add": self._add,
            "connect": self._connect,
            "change": self._change,
            "set_state": self._set_state,
            "remove": self._remove,
        }[tool]
        before = (len(self.commands), len(self.ops), self.last, set(self.drawn), dict(self.bars))
        if tool != "remove":
            self._before_removing = None
        elif self._before_removing is None:
            self._before_removing = (self.elements(), self.refs, self.screen)
        try:
            call(args, heard)
        except Exception:
            while len(self.commands) > before[0]:
                self.commands.pop()
                for cmd in self._undo.pop():
                    self.editor.apply(cmd)
            del self.ops[before[1] :]
            self.last, self.drawn, self.bars = before[2], before[3], before[4]
            self._net = self._elements = self._taken = None
            self._numbers = {}
            raise
        self.screen = with_selected(self.screen, self.show)
        self._before = Drawn()

    # ------------------------------------------------------------------ the copy
    @property
    def net(self) -> Topology:
        if self._net is None:
            self._net = Topology(self.editor, self.picker.library, self.nominal_kv)
        return self._net

    def _do(self, cmd: _Cmd) -> None:
        try:
            self._undo.append(self.editor.apply(cmd))
        except CommandError as exc:
            raise DrawError(self._spoken(exc.message)) from exc
        self.commands.append(cmd)
        self._net = self._elements = None

    def _spoken(self, message: str) -> str:
        """An error of the editor in the user's words: "transformer:TR-7: tap_position ..." names the element."""
        ref, colon, rest = message.partition(": ")
        return f"{self._name(ref)}: {rest.replace('_', ' ')}" if colon and self._exists(ref) else message

    def _exists(self, ref: str) -> bool:
        kind, _, key = ref.partition(":")
        if kind == "node":
            return key in self.editor.nodes
        if kind == "section":
            return key in self.editor.sections
        return kind in DeviceType and (DeviceType(kind), key) in self.editor.devices

    def _device(self, ref: str) -> Device | None:
        """The device a ref names: the conductor for a section, None for a node or a section without one."""
        kind, _, key = ref.partition(":")
        if kind == "section":
            return next((d for d in self.net.on.get(key, ()) if d.type.is_conductor), None)
        return None if kind == "node" else self.editor.devices.get((DeviceType(kind), key))

    def _name(self, ref: str) -> str:
        """An element in words: its name, else its kind and number ("transformer DT1", "line S3")."""
        kind, _, key = ref.partition(":")
        if kind == "node":
            return self.editor.nodes[key].label or f"node {short(key)}"
        device = self._device(ref)
        if device is None:
            return f"section {short(key)}"
        return device.label or f"{kind_name(device.type.value)} {short(key)}"

    def _new_id(self, prefix: str) -> str:
        if self._taken is None:
            named = [(n.id, n.label) for n in self.editor.nodes.values()]
            named += [(d.id, d.label) for d in self.editor.devices.values()]
            named += [(s, None) for s in self.editor.sections]
            self._taken = {_key(name) for id_, label in named for name in (short(id_), label)}
        n = self._numbers.get(prefix, 0) + 1
        while _key(f"{prefix}{n}") in self._taken:
            n += 1
        self._numbers[prefix] = n
        return f"{self.feeder}:{prefix}{n}"

    # ------------------------------------------------------------------ which elements, which places
    def _meant(
        self,
        raw: Any,
        missing: str,
        heard: str,
        *,
        adding: bool = False,
        every: bool = False,
        among: tuple[list[Element], Drawn, ScreenContext] | None = None,
    ) -> list[str]:
        """The refs a target names (:func:`gridwright.voice.selectors.resolve`), or the question which one. ``among``: the
        elements, what was drawn and the screen to look it up in, when that is not how they are now."""
        target = parse_target(raw)
        if target is None:
            raise QuestionError("Which one?", missing)
        if every:
            target = replace(target, all=True)
        whole = feeder_wide(target, heard, adding=adding)
        found, drawn, screen = among or (self.elements(), self.refs, self.screen)
        result = resolve(target, found, screen, drawn, whole=whole)
        if result.question:
            raise QuestionError(result.question, missing, result.candidates)
        there = {e.ref for e in found} if among else set()
        refs = [r for r in result.refs if r in there or self._exists(r)]
        if not refs:
            raise DrawError(result.missing or "Nothing is selected")
        if len(refs) > MAX_ELEMENTS:
            raise DrawError(f"That is more than {MAX_ELEMENTS} elements, the most I do at a time")
        return refs

    def _spot(self, ref: str, implied: bool = False) -> Spot:
        """Where equipment attached to an element goes: its end away from the source."""
        kind, _, key = ref.partition(":")
        name = self._name(ref)
        if kind == "node":
            return Spot(key, name, implied=implied)
        device = self._device(ref)
        section = self.editor.sections[key if kind == "section" or device is None else device.section_id]
        on = self.net.on.get(section.id, [])
        if on and all(d.type in _SHUNTS for d in on):  # beside a load, not behind it
            return Spot(self.net.near_end(section), name, None, section.id, implied)
        line = section.id if device and (device.type.is_conductor or device.type.is_switching) else None
        if line and not any(d.type.is_conductor for d in on):
            line = None
        return Spot(self.net.far_end(section), name, line, section.id, implied)

    def _where(self, args: dict[str, Any], count: int, heard: str) -> tuple[list[Spot], int]:
        """The places an ``add`` is about, and how many go at each."""
        each = bool(_PLACE_EACH.search(heard)) or (args.get("each") is True and not _SIZE_EACH.search(heard))
        target = parse_target(args["at"]) if args.get("at") else None
        here = [r for r in current(self.screen, self.refs) if self._exists(r)] or list(self.last)
        if target is not None and (target.described or target.ordinal or target.ref or here):
            each = each or target.all
            refs = self._meant(args["at"], "at", heard, adding=True, every=each)
            implied = False
        else:
            refs, implied = here, set(here) <= set(self.last)
        if said := self._place_said(target, refs, heard):
            refs, implied = said, False
        if refs:
            spots = list({(s.node, s.line): s for s in (self._spot(r, implied) for r in refs)}.values())
        elif self.editor.sections:
            raise QuestionError("Where should it go? Select an element, or say which one", "at")
        else:  # an empty feeder starts at its head
            head = self.editor.nodes[self.editor.head_node_id]
            spots = [Spot(head.id, head.label or "the start of the feeder", implied=True)]
        places = len(spots)
        if places == 1:
            per = count
        elif each:
            shared = count >= places and count % places == 0
            many = _MANY_EACH.search(heard) and not _ONE_EACH.search(heard)
            per = count // places if shared and not many else count
        elif count == places:  # "two transformers" after two lines
            per = 1
        elif count == 1 and implied:  # drawing goes on from the last one
            spots, per = spots[-1:], 1
        else:
            share = count // places if count % places == 0 else count
            some = "On" if count == 1 else f"{share} on"
            only = "only" if count == 1 else f"all {count}"
            raise QuestionError(f"{some} each of the {places}, or {only} on the last one?", "each", refs)
        if len(spots) * per > MAX_ELEMENTS:
            raise DrawError(
                f"That would add {len(spots) * per} elements; I can add up to {MAX_ELEMENTS} at a time"
            )
        return spots, per

    def _place_said(self, target: Target | None, refs: Sequence[str], heard: str) -> list[str]:
        """The place the words name ("extend S3", "at the breaker") when the call has none, or one the words say nothing of.
        Empty when there is nothing to put right."""
        if target is not None:
            named = any(_key(n) in _key(heard) for n in (target.id, target.label) if n)
            if target.ref or named or (target.kind and re.search(rf"\b{target.kind}", heard, re.I)):
                return []
        if _AT_IT.search(heard):
            return []
        if found := self._named(heard):
            return found if len(found) == 1 and found[0] not in refs else []
        kinds = {kind.lower() for kind in _AT_KIND.findall(heard)}
        here = {e.kind for e in self.elements() if e.ref in refs}
        if len(kinds) != 1 or here & KIND_WORDS[(kind := kinds.pop())]:
            return []
        return self._meant({"kind": kind}, "at", heard, adding=True)

    def _named(self, heard: str) -> list[str]:
        """The elements the words name as a place, by number ("TR 7") or name ("behind the school road transformer")."""
        words = re.findall(r"[a-z0-9]+", heard.lower())
        run, said = "".join(words), {*words, *(a + b for a, b in pairwise(words))}

        def place(name: str | None, *, label: bool) -> bool:
            key = _key(name)
            there = (
                len(key) > 3 and key in run
                if label
                else key in said and not key.isdigit() and not key.isalpha()
            )
            parts = re.findall(r"[a-z]+|\d+", (name or "").lower())
            return there and re.search(_AT_NAME + r"[\s-]*".join(parts) + r"\b", heard, re.I) is not None

        found = [
            e.ref for e in self.elements() if place(short(e.id), label=False) or place(e.label, label=True)
        ]
        return list(dict.fromkeys(found))

    # ------------------------------------------------------------------ add
    def _add(self, args: dict[str, Any], heard: str) -> None:
        kind = str(args.get("kind") or "").strip().lower()
        if kind not in DRAW_KINDS:
            raise DrawError(
                "I can add busbars, lines, transformers, switchgear, loads, capacitors, PV and batteries"
            )
        said = args.get("count")
        count = int(said) if isinstance(said, int | float) and not isinstance(said, bool) else 1
        if not 1 <= count <= MAX_ELEMENTS:
            raise DrawError(f"I can add 1 to {MAX_ELEMENTS} elements at a time")
        old = {f"node:{n}" for n in self.editor.nodes} - self.drawn
        spots, per = self._where(args, count, heard)
        many = sum(1 for s in spots if f"node:{s.node}" in old) > CONFIRM_SPOTS
        name = as_written(args.get("name"))
        made: list[_Made] = []
        for spot in spots:
            for _ in range(per):
                label = f"{name} {len(made) + 1}" if name and len(spots) * per > 1 else name
                made.append(self._add_one(kind, spot, args, heard, label, alone=per == 1))
        self.last = tuple(m.ref for m in made)
        self.show = list(self.last)
        self.added = True
        self.ops.append(
            Op(
                "Added",
                "Add",
                self._made_text(kind, made),
                note=", ".join(dict.fromkeys(n for m in made for n in m.notes if n)),
                confirm=bool(made[0].warning) or (many and self.confirm_changes),
                warning=made[0].warning,
            )
        )

    def _made_text(self, kind: str, made: Sequence[_Made]) -> str:
        """ "2 transformers, 75 kVA each: DT1 at line S1 and DT2 at line S2" """
        name, at = kind_name(kind), "from" if kind in ("line", "cable") else "at"
        ids = [self._label(m.ref) for m in made]
        detail = made[0].detail
        places = list(dict.fromkeys(m.at for m in made))
        if len(made) == 1:
            title = ids[0] if kind == "busbar" else f"{name} {ids[0]}"
            return f"{title}{f', {detail},' if detail else ''} {at} {places[0]}"
        text = f"{len(made)} {plural(name)}{f', {detail} each' if detail else ''}"
        if len(places) == 1:
            text += f"{',' if detail else ''} {at} {places[0]}"
        if len(made) > 4:
            return text
        own = ids if len(places) == 1 else [f"{i} {at} {m.at}" for i, m in zip(ids, made, strict=True)]
        return f"{text}: {listed(own)}"

    def _label(self, ref: str) -> str:
        """An element's name or number alone: "DT1"."""
        kind, _, key = ref.partition(":")
        device = None if kind == "node" else self._device(ref)
        label = self.editor.nodes[key].label if kind == "node" else device.label if device else None
        return label or short(key)

    def _add_one(
        self, kind: str, spot: Spot, args: dict[str, Any], heard: str, name: str | None, *, alone: bool
    ) -> _Made:
        if kind == "busbar":
            turned = str(args.get("orientation") or "").strip().lower()
            if turned not in _TURNED and (said := _TURN.search(heard)):
                turned = said.group(1).lower()
            return self._busbar(spot, _TURNED.get(turned), name)
        want = Want(args.get("rating"), _text(args.get("type")), heard)
        dtype = DEVICE_OF[kind]
        if dtype.is_conductor:
            return self._line(kind, spot, want, args, name)
        if dtype in _SHUNTS:
            return self._shunt(kind, dtype, spot, want, args, name)
        return self._series(kind, dtype, spot, want, name, alone=alone)

    def _busbar(self, spot: Spot, turned: str | None, name: str | None) -> _Made:
        """A node labelled "BUS ...": that is what draws it as a bar."""
        used = {_key(n.label) for n in self.editor.nodes.values() if n.label}
        if name:
            label = name if "bus" in name.lower() else f"BUS {name}"
        else:
            label = next(f"BUS {n}" for n in range(1, 10_000) if _key(f"BUS {n}") not in used)
        node = self.editor.nodes[spot.node]
        ends = len(self.net.at.get(node.id, ()))
        if f"node:{node.id}" in self.drawn and not node.label and ends == 1:
            bus = node.id  # the line or transformer just drawn ends at the busbar
            self._do(UpdateNode(id=bus, label=label))
        else:
            _, phase = self.net.supply(node.id)
            bus = self._new_node(node.id, JUMPER_M, label)
            self._new_section(node.id, bus, phase)
        self.bars[bus] = turned
        return _Made(f"node:{bus}", spot.name)

    def _line(self, kind: str, spot: Spot, want: Want, args: dict[str, Any], name: str | None) -> _Made:
        pick = self.picker.new(self.net, kind, spot.node, want)
        length = self._metres(args.get("length"), "length")
        note = "" if length else "the usual length here"
        length = length or self._usual_length()
        phase = phases_for(self.net, pick.record, spot.node)
        way = _WAYS.get(str(args.get("direction") or "").strip().lower())
        end = self._new_node(spot.node, length, way=way)
        section = self._new_section(spot.node, end, phase)
        ref = self._new_device(
            DeviceType(pick.record.type.value),
            section,
            DeviceLocation.BODY,
            pick.record,
            length_m=round(length, 2),
            label=name,
        )
        return _Made(ref, spot.name, f"{number(length)} m", (note, pick.why), pick.warning)

    def _series(
        self, kind: str, dtype: DeviceType, spot: Spot, want: Want, name: str | None, *, alone: bool
    ) -> _Made:
        """A transformer, switchgear or a regulator: on the line it is drawn at or before the transformer it protects,
        else on a short section of its own."""
        transformer = dtype is DeviceType.TRANSFORMER
        node, at = spot.node, spot.name
        section: str | None = None
        location = DeviceLocation.TO if transformer else DeviceLocation.BODY
        protects: Equipment | None = None
        fed = self._transformer_on(spot.home)
        if fed is not None and spot.home and not _BEYOND.search(want.heard):
            node = self.net.near_end(self.editor.sections[spot.home])
            if not transformer:  # a fuse "on the transformer" goes before it, on its own section
                protects = self.net.record(fed)
                twin = next((d for d in self.net.on[spot.home] if d.type is dtype), None)
                if twin is not None:
                    raise DrawError(f"{self._name(fed.uid)} already has {self._name(twin.uid)}")
                section, location = spot.home, self._side(spot.home, node)
                if not self._free(section, location):
                    location = DeviceLocation.BODY
            else:
                at = f"the same place as {at}"
        elif spot.line and alone and not transformer:
            near = self.net.near_end(self.editor.sections[spot.line])
            words = want.heard
            start = bool(_AT_START.search(words)) or not (spot.implied or _AT_END.search(words))
            side = self._side(spot.line, near if start else spot.node)
            if self._free(spot.line, side):
                section, location = spot.line, side
                node = near if start else spot.node
            elif not spot.implied:
                section = spot.line
        pick = self.picker.new(self.net, kind, node, want, protects=protects)
        if section is None:
            phase = phases_for(self.net, pick.record, node)
            section = self._new_section(node, self._new_node(node, STUB_M), phase)
            if dtype.is_switching:
                location = DeviceLocation.FROM
        fields: dict[str, Any] = {"label": name}
        if dtype.is_switching:
            fields["phase"] = self.editor.sections[section].phase
        if kind == "isolator":
            fields["attributes"] = {"cim_type": "Disconnector"}
        ref = self._new_device(dtype, section, location, pick.record, **fields)
        return _Made(ref, at, size_text(pick.record), (pick.why,), pick.warning)

    def _transformer_on(self, section_id: str | None) -> Device | None:
        on = self.net.on.get(section_id, ()) if section_id else ()
        return next((d for d in on if d.type is DeviceType.TRANSFORMER), None)

    def _side(self, section_id: str, node: str) -> DeviceLocation:
        return (
            DeviceLocation.FROM if self.editor.sections[section_id].from_node == node else DeviceLocation.TO
        )

    def _free(self, section_id: str, location: DeviceLocation) -> bool:
        return not any(d.location is location for d in self.net.on.get(section_id, ()))

    def _shunt(
        self,
        kind: str,
        dtype: DeviceType,
        spot: Spot,
        want: Want,
        args: dict[str, Any],
        name: str | None,
    ) -> _Made:
        """A load, capacitor, PV system, battery or generator, at the end of a short section of its own."""
        record: Equipment | None = None
        attributes: dict[str, Any] = {}
        notes: tuple[str, ...] = ()
        warning = ""
        said = quantity(want.rating)
        if dtype is DeviceType.SHUNT_CAPACITOR:
            pick = self.picker.new(self.net, kind, spot.node, want)
            record, notes, warning = pick.record, (pick.why,), pick.warning
            detail = size_text(record)
            size = 0.0
        else:
            unit = rated_in(dtype)
            if dtype is not DeviceType.BESS:
                said = _power(said or quantity(args.get("energy")))
            elif said and said[1] == "kWh" and not args.get("energy"):
                args["energy"], said = args.pop("rating"), None  # "a 100 kWh battery": what it stores
            if said is None:
                raise QuestionError(f"How many {unit} is the {kind_name(kind)}?", "rating")
            size = in_unit(dtype, said)
            detail = f"{number(size)} {said[1] or unit}"
        if dtype.is_der:
            attributes = {"kw": round(size, 3), "added_by": "voice"}
            if said and said[1] == "kVA":
                attributes["kva"] = round(size, 3)
            if dtype is DeviceType.BESS:
                stored = quantity(args.get("energy"))
                if stored and stored[1] == "kW" and stored != said:
                    stored = (stored[0], "kWh")  # "a hundred kilowatt hours", as it may be written
                if stored is None or stored[0] <= 0 or stored[1] not in (None, "kWh"):
                    raise QuestionError("How many kWh can the battery store?", "energy")
                attributes["kwh"] = round(stored[0], 3)
                detail += f" and {number(stored[0])} kWh"
        _, phase = self.net.supply(spot.node)
        section = self._new_section(spot.node, self._new_node(spot.node, STUB_M), phase)
        ref = self._new_device(dtype, section, DeviceLocation.TO, record, label=name, attributes=attributes)
        if dtype is DeviceType.SPOT_LOAD:
            device_id = ref.split(":", 1)[1]
            self._do(AddLoad(load=self._customer(device_id, size, said[1] if said else None, phase)))
        return _Made(ref, spot.name, detail, notes, warning)

    def _customer(self, device_id: str, size: float, unit: str | None, phase: Phase) -> CustomerLoad:
        """The customer of a load, of the feeder's usual class and power factor."""
        others = list(self.editor.loads.values())
        classes = Counter(ld.consumer_class for ld in others)
        factor = statistics.median(ld.power_factor_pct for ld in others) if others else 90.0
        return CustomerLoad(
            device_id=device_id,
            customer_id=f"{device_id}-C1",
            consumer_class=classes.most_common(1)[0][0] if classes else "MIX",
            kva=round(size * 100.0 / factor if unit == "kW" and factor else size, 3),
            power_factor_pct=factor,
            phase=phase,
        )

    # ------------------------------------------------------------------ new nodes, sections, devices
    def _new_node(self, at: str, metres: float, label: str | None = None, way: float | None = None) -> str:
        """A node ``metres`` from ``at`` on the map (nowhere on a feeder without map positions)."""
        here = self.editor.nodes[at].lonlat
        lonlat = offset(here, self._bearing(at, here, way), metres) if here is not None else None
        node = Node(id=self._new_id("N"), lonlat=lonlat, label=label)
        self._do(AddNode(node=node))
        self.drawn.add(f"node:{node.id}")
        return node.id

    def _new_section(self, a: str, b: str, phase: Phase) -> str:
        section = Section(id=self._new_id("S"), from_node=a, to_node=b, phase=phase)
        self._do(AddSection(section=section))
        self.drawn.add(f"section:{section.id}")
        return section.id

    def _new_device(
        self,
        dtype: DeviceType,
        section: str,
        location: DeviceLocation,
        record: Equipment | None,
        **fields: Any,
    ) -> str:
        """Add a device; returns its ref (a conductor is named by its section)."""
        device = Device(
            id=section if dtype.is_conductor else self._new_id(_PREFIX[dtype]),
            type=dtype,
            section_id=section,
            location=location,
            equipment_id=record.id if record else None,
            **fields,
        )
        self._do(AddDevice(device=device))
        ref = f"section:{section}" if dtype.is_conductor else device.uid
        self.drawn.add(ref)
        return ref

    def _bearing(self, node: str, here: tuple[float, float], said: float | None) -> float:
        """The direction new equipment leaves a node in: the one said, else straight on when nothing is there."""
        net = self.net

        def leaves(s: Section) -> float | None:
            points = [self.editor.nodes[s.from_node].lonlat, *s.vertices, self.editor.nodes[s.to_node].lonlat]
            ordered = points if s.from_node == node else points[::-1]
            return next((bearing(here, p) for p in ordered if p and haversine_m(here, p) > 0.5), None)

        taken = [b for s in net.at.get(node, ()) if (b := leaves(s)) is not None]
        ahead = 90.0
        for _, before in net.path(node):
            point = self.editor.nodes[before].lonlat
            if point is not None and haversine_m(here, point) > 0.5:
                ahead = (bearing(here, point) + 180.0) % 360.0
                break
        if said is not None:
            ahead = said

        def room(way: float) -> float:
            return min((abs((way - t + 180.0) % 360.0 - 180.0) for t in taken), default=180.0)

        turns, enough = ((0, 20, -20, 40, -40), 15.0) if said is not None else ((0, 90, -90, 45, -45), 40.0)
        for turn in turns:
            if room(ahead + turn) >= enough:
                return (ahead + turn) % 360.0
        return ahead if said is not None else max((k * 15.0 for k in range(24)), key=room)

    def _metres(self, said: Any, missing: str) -> float | None:
        """A length in metres; None when none was said."""
        if said is None or said == "":
            return None
        read = quantity(said)
        if read is None or read[0] <= 0 or read[1] not in (None, "m"):
            raise QuestionError("How many metres?", missing)
        return read[0]

    def _usual_length(self) -> float:
        lengths = [
            d.length_m for d in self.editor.devices.values() if d.type.is_conductor and d.length_m is not None
        ]
        usual = [m for m in lengths if m >= 5]
        return max(5.0, 5.0 * round(statistics.median(usual) / 5.0)) if usual else LINE_M

    # ------------------------------------------------------------------ connect
    def _connect(self, args: dict[str, Any], heard: str) -> None:
        """A line between two elements that are there already."""
        a, b = (self._one(args.get(end), end, heard) for end in ("from", "to"))
        names = f"{self._name(a)} to {self._name(b)}"
        ends = [(x, y) for x in self._ends(a) for y in self._ends(b) if x != y]
        if not ends:
            raise DrawError("Both ends are the same place")
        level = {n: self.net.supply(n)[0] for pair in ends for n in pair}
        alike = [(x, y) for x, y in ends if _same_kv(level[x], level[y])]
        if not alike:
            x, y = ends[0]
            raise DrawError(
                f"One end is at {number(level[x] or 0)} kV and the other at {number(level[y] or 0)} kV"
            )
        x, y = alike[0]
        if any({s.from_node, s.to_node} == {x, y} for s in self.net.at.get(x, ())):
            raise DrawError("They are connected already")
        kind = "cable" if str(args.get("kind") or "").lower() == "cable" else "line"
        pick = self.picker.new(self.net, kind, x, Want(args.get("rating"), _text(args.get("type")), heard))
        here, there = self.editor.nodes[x].lonlat, self.editor.nodes[y].lonlat
        length = self._metres(args.get("length"), "length") or (
            max(1.0, haversine_m(here, there)) if here and there else self._usual_length()
        )
        loop = self.net.reached(x) and self.net.reached(y)
        section = self._new_section(x, y, self.net.supply(x)[1])
        ref = self._new_device(
            DeviceType(pick.record.type.value),
            section,
            DeviceLocation.BODY,
            pick.record,
            length_m=round(length, 2),
        )
        self.last, self.show, self.added = (ref,), [ref], True
        what = f"{names} with {number(round(length))} m of {kind_name(pick.record.type.value)}"
        what += " (this closes a loop)" if loop else ""
        confirm = loop and self.confirm_changes and not {a, b} <= self.drawn
        self.ops.append(Op("Connected", "Connect", what, pick.why, confirm, pick.warning))

    def _one(self, raw: Any, end: str, heard: str) -> str:
        question = f"{end.capitalize()} which element?"
        if not raw:
            raise QuestionError(question, end)
        refs = self._meant(raw, end, heard)
        if len(refs) > 1:
            raise QuestionError(question, end, refs)
        return refs[0]

    def _ends(self, ref: str) -> list[str]:
        """The nodes a line can be connected to: an element's far end; of a transformer either side."""
        spot = self._spot(ref)
        if spot.home and self._transformer_on(spot.home):
            return [spot.node, self.net.near_end(self.editor.sections[spot.home])]
        return [spot.node]

    # ------------------------------------------------------------------ change
    def _change(self, args: dict[str, Any], heard: str) -> None:
        said, value = _text(args.get("property")), args.get("value")
        prop = _property_meant(said, value)
        if prop == "state":
            self._set_state({"target": args.get("target"), "state": value}, heard)
            return
        refs = self._meant(args.get("target") or {"which": "selected"}, "target", heard)
        if said and said.lower() in ("load", "demand"):
            refs = [self._load_of(r) for r in refs]
        if prop == "name" and len(refs) > 1:
            raise QuestionError("Which one?", "target", refs)
        names = [self._name(r) for r in refs]
        ours = all(r in self.drawn for r in refs)
        done: list[tuple[str, str, str, str]] = []
        for name, ref in zip(names, refs, strict=True):
            if out := self._change_one(ref, prop, said, value):
                done.append((name, *out))
        if not done:
            verb = "are" if len(refs) > 1 else "is"
            raise DrawError(f"{listed(names[:4])} {verb} like that already")
        self.show = refs
        who = listed([d[0] for d in done]) if len(done) <= 4 else f"{len(done)} elements"
        _, of, before, after = done[0]
        verbs = {"name": ("Renamed", "Rename"), "orientation": ("Turned", "Turn")}
        did, do = verbs.get(prop or "", ("Changed", "Change"))
        if prop == "orientation":
            what = f"{who} {after}"
        else:
            start = f" from {before}" if before and len(done) == 1 and prop != "name" else ""
            what = f"{f'the {of} of ' if of else ''}{who}{start} to {after}"
        confirm = self.confirm_changes and not ours and prop != "orientation"
        self.ops.append(Op(did, do, what, confirm=confirm))

    def _load_of(self, ref: str) -> str:
        """The load meant by "the load of DT1": the element itself, or the one load a transformer feeds."""
        device = self._device(ref)
        if device is None or device.type is DeviceType.SPOT_LOAD:
            return ref
        section = self.editor.sections[device.section_id]
        _, beyond = self.net.beyond(self.net.far_end(section))
        loads = [
            d.uid
            for s in (section.id, *beyond)
            for d in self.net.on.get(s, ())
            if d.type is DeviceType.SPOT_LOAD
        ]
        if not loads:
            raise DrawError(f"{self._name(ref)} has no load to change")
        if len(loads) > 1:
            some = [self._name(r) for r in loads[:4]]
            raise QuestionError(f"Which one: {listed(some, 'or')}?", "target", loads)
        return loads[0]

    def _change_one(
        self, ref: str, prop: str | None, said: str | None, value: Any
    ) -> tuple[str, str, str] | None:
        """One element's change: (the property in words, before, after); None when it is like that already."""
        kind, _, key = ref.partition(":")
        device = self._device(ref)
        if prop == "orientation":
            turned = _TURNED.get(str(value or "").strip().lower())
            bars = {e.ref for e in self.elements() if e.kind == "busbar"}
            if ref not in bars:
                raise DrawError(f"Only busbars can be turned, not {self._name(ref)}")
            if turned is None:
                raise QuestionError("Vertical or horizontal?", "value")
            self.bars[key] = turned
            return "", "", turned
        if prop == "name":
            name = as_written(value)
            if not name:
                raise QuestionError("What should it be called?", "value")
            if kind == "node":
                if "bus" in (self.editor.nodes[key].label or "").lower() and "bus" not in name.lower():
                    name = f"BUS {name}"  # the label is what draws it as a bar
                self._do(UpdateNode(id=key, label=name))
            elif device is not None:
                self._do(UpdateDevice(type=device.type, id=device.id, label=name))
            return "", self._name(ref), name
        if device is None:
            raise DrawError(f"{self._name(ref)} has a name to change; the ratings are its equipment's")
        if prop == "length":
            return self._relength(device, value)
        if prop in ("rating", "type"):
            return self._rerate(device, value, by_type=prop == "type")
        return self._set_setting(device, said or "", value)

    def _relength(self, device: Device, value: Any) -> tuple[str, str, str] | None:
        if not device.type.is_conductor:
            raise DrawError(f"Only lines and cables have a length, not {self._name(device.uid)}")
        length = self._metres(value, "value")
        if length is None:
            raise QuestionError("How many metres?", "value")
        if device.length_m == length:
            return None
        self._do(UpdateDevice(type=device.type, id=device.id, length_m=round(length, 2)))
        return "length", f"{number(device.length_m)} m" if device.length_m else "", f"{number(length)} m"

    def _rerate(self, device: Device, value: Any, *, by_type: bool) -> tuple[str, str, str] | None:
        """Another size or type: the library record for it, a load's kVA, or a PV system's kW."""
        if device.type is DeviceType.SPOT_LOAD or device.type.is_der:
            said = quantity(value)
            if device.type is not DeviceType.BESS:
                said = _power(said)
            unit = rated_in(device.type)
            if said is None:
                raise QuestionError(f"To how many {unit}?", "value")
            size = in_unit(device.type, said, "value")
            if device.type is DeviceType.SPOT_LOAD:
                return self._resize_load(device, size, said[1] or unit)
            return self._resize_der(device, size)
        old = self.net.record(device)
        new = self.picker.other(self.net, device, value, by_type=by_type)
        if new.id == device.equipment_id:
            return None
        self._do(UpdateDevice(type=device.type, id=device.id, equipment_id=new.id))
        before, after = size_text(old) if old else "", size_text(new)
        if by_type or before == after:  # the same rating of another make: name the types
            before, after = old.id if old else "", new.id
        return "", before, after

    def _resize_load(self, device: Device, size: float, unit: str) -> tuple[str, str, str] | None:
        customers = [ld for ld in self.editor.loads.values() if ld.device_id == device.id]
        if not customers:
            phase = self.editor.sections[device.section_id].phase
            self._do(AddLoad(load=self._customer(device.id, size, unit, phase)))
            return "", "", f"{number(size)} {unit}"
        share = {
            ld.customer_id: ld.kva * (ld.power_factor_pct / 100 if unit == "kW" else 1) for ld in customers
        }
        now = sum(share.values())
        if abs(now - size) < 0.005:
            return None
        for ld in customers:
            kva = ld.kva * size / now if now > 0 else size / len(customers)
            self._do(RemoveLoad(device_id=ld.device_id, customer_id=ld.customer_id))
            self._do(AddLoad(load=ld.model_copy(update={"kva": round(kva, 3)})))
        return "", f"{number(round(now, 1))} {unit}", f"{number(size)} {unit}"

    def _resize_der(self, device: Device, size: float) -> tuple[str, str, str] | None:
        attributes = {k: v for k, v in device.attributes.items() if k != SETTINGS_KEY}
        before, kva = attributes.get("kw"), attributes.get("kva")
        if before == size:
            return None
        attributes["kw"] = round(size, 3)
        if isinstance(kva, int | float) and kva < size:
            attributes["kva"] = round(size, 3)
        self._do(UpdateDevice(type=device.type, id=device.id, attributes=attributes))
        return "", f"{number(before)} kW" if isinstance(before, int | float) else "", f"{number(size)} kW"

    def _set_setting(self, device: Device, said: str, value: Any) -> tuple[str, str, str] | None:
        """A setting of the device, named loosely ("tap", "pickup current")."""
        props = properties_of(EquipmentType.for_device(device.type))
        prop = _find_property(props, said)
        if prop is None:
            settings = [p.label.lower() for p in props if p.group == "setting"][:4]
            can = listed(["the rating", "the name", *(f"the {s}" for s in settings)])
            raise DrawError(f'{self._name(device.uid)} has no "{said}". I can change {can}')
        label = prop.label[:1].lower() + prop.label[1:]
        if prop.group != "setting":
            raise DrawError(f"The {label} comes with the equipment type: change the rating or the type")
        new = _setting_value(prop, value)
        if new is None:
            choices = f": {listed(prop.options, 'or')}" if prop.options else ""
            raise QuestionError(f"To what {label}{choices}?", "value")
        now = (device.attributes.get(SETTINGS_KEY) or {}).get(prop.key, prop.default)
        if now == new:
            return None
        self._do(UpdateDevice(type=device.type, id=device.id, settings={prop.key: new}))
        unit = f" {prop.unit}" if prop.unit else ""
        return label, "" if now is None else f"{_shown(now)}{unit}", f"{_shown(new)}{unit}"

    # ------------------------------------------------------------------ switch, remove
    def _set_state(self, args: dict[str, Any], heard: str) -> None:
        state = _STATES.get(str(args.get("state") or "").strip().lower())
        if state is None:
            raise QuestionError("Open or closed?", "state")
        target = args.get("target") or {"which": "selected"}
        try:
            refs = self._meant(target, "target", heard)
        except QuestionError as exc:  # "close the switch": of several, only one that is open can be meant
            can = [e for e in self.elements() if e.ref in exc.options and self._turns(e.ref, state)]
            among = (can, self.refs, self.screen)
            refs = self._meant(target, "target", heard, among=among) if can else list(exc.options)
        found = [(r, self._device(r)) for r in refs]
        for ref, device in found:
            if device is None or not device.type.is_switching:
                raise DrawError(f"{self._name(ref)} cannot be opened or closed")
        turn = [d for _, d in found if d is not None and d.state is not state]
        if not turn:
            names = listed([self._name(r) for r in refs]) if len(refs) <= 4 else f"All {len(refs)}"
            raise DrawError(f"{names} {'are' if len(refs) > 1 else 'is'} {state.value} already")
        before = NetworkGraph(self.editor.network())
        for d in turn:
            phase = Phase.NONE if state is SwitchState.OPEN else self.editor.sections[d.section_id].phase
            self._do(UpdateDevice(type=d.type, id=d.id, state=state, phase=phase))
        self.show = [d.uid for d in turn]
        names = listed([self._name(r) for r in self.show]) if len(turn) <= 4 else f"{len(turn)} switches"
        did, do = ("Opened", "Open") if state is SwitchState.OPEN else ("Closed", "Close")
        confirm = self.confirm_changes and not set(self.show) <= self.drawn
        effect = self._effect(before, {d.uid for d in turn})
        self.ops.append(Op(did, do, f"{names}{effect}", confirm=confirm))

    def _turns(self, ref: str, state: SwitchState) -> bool:
        """Whether an element can be opened or closed and is not in that state yet."""
        device = self._device(ref)
        return device is not None and device.type.is_switching and device.state is not state

    def _effect(self, before: NetworkGraph, but: Container[str] = ()) -> str:
        """What an operation does to the supply, in words: " (12 loads lose supply)". ``but``: the switches operated."""
        after = NetworkGraph(self.editor.network())
        dark = before.energised_nodes - after.energised_nodes
        lit = after.energised_nodes - before.energised_nodes
        parts = []
        for nodes, one, more in ((dark, "loses", "lose"), (lit, "gets", "get")):
            here = [
                d
                for d in self.editor.devices.values()
                if not d.type.is_conductor
                and d.uid not in but
                and self.net.far_end(self.editor.sections[d.section_id]) in nodes
            ]
            loads = sum(1 for d in here if d.type is DeviceType.SPOT_LOAD)
            if n := loads or len(here):
                what = "load" if loads else "element"
                parts.append(f"{n} {what if n == 1 else plural(what)} {one if n == 1 else more} supply")
        if len(after.loop_sections) > len(before.loop_sections):
            parts.append("this closes a loop")
        return f" ({', '.join(parts)})" if parts else ""

    def _remove(self, args: dict[str, Any], heard: str) -> None:
        """Always read back, whatever was drawn when: a misheard word must not delete anything."""
        target = args.get("target") or {"which": "selected"}
        refs = self._meant(target, "target", heard, among=self._before_removing)
        refs = [r for r in refs if self._exists(r)]
        if not refs:  # it went with the one before it ("the transformer and its load")
            return
        names = [self._name(r) for r in refs]
        before = NetworkGraph(self.editor.network())
        along: list[str] = []
        for ref in refs:
            along += [n for n in self._remove_one(ref) if n not in names and n not in along]
        what = listed(names) if len(names) <= 4 else f"{len(names)} elements"
        if along:
            what += f" with {listed(along) if len(along) <= 4 else f'the {len(along)} elements on it'}"
        self.last = tuple(r for r in self.last if self._exists(r))
        self.drawn = {r for r in self.drawn if self._exists(r)}
        self.show = []
        self.ops.append(Op("Removed", "Remove", f"{what}{self._effect(before)}", confirm=True))

    def _remove_one(self, ref: str) -> list[str]:
        """Remove one element and what cannot stay without it; returns the names of the latter."""
        kind, _, key = ref.partition(":")
        if not self._exists(ref):
            return []  # it went with one before it
        if kind == "node":
            self._remove_node(key)
            return []
        if kind == "section":
            on = [self._name(d.uid) for d in self.net.on.get(key, ()) if not d.type.is_conductor]
            self._drop([key])
            return on
        device = self.editor.devices[(DeviceType(kind), key)]
        section = self.editor.sections[device.section_id]
        others = [d for d in self.net.on[section.id] if d.uid != device.uid]
        _, beyond = self.net.beyond(self.net.far_end(section))
        if device.type is DeviceType.TRANSFORMER:
            # what it feeds goes with it when that is only loads and the like; they cannot hang on the high-voltage side
            fed = [d for s in beyond for d in self.net.on.get(s, ())]
            if any(d.type not in _SHUNTS for d in fed) or len(fed) > MAX_ELEMENTS:
                raise DrawError(f"{self._name(ref)} still feeds {len(fed)} elements; remove those first")
            fed += [d for d in others if d.type in _SHUNTS]
            names = [self._name(d.uid) for d in fed]
            self._drop(beyond)
            others = [d for d in others if d.type not in _SHUNTS]
            for d in (device, *(d for d in fed if d.section_id == section.id)):
                if others:
                    self._do(RemoveDevice(type=d.type, id=d.id))
            if not others:
                self._drop([section.id])
            return names
        if others or beyond:
            self._do(RemoveDevice(type=device.type, id=device.id))
        else:
            self._drop([section.id])
        return []

    def _remove_node(self, node_id: str) -> None:
        """A busbar (or a bare node): only when nothing goes on from it."""
        name = self._name(f"node:{node_id}")
        at = self.net.at.get(node_id, [])
        if node_id == self.editor.head_node_id:
            raise DrawError(f"{name} is the start of the feeder and stays")
        if len(at) > 1:
            more = len(at) - 1
            raise DrawError(
                f"{name} still has {more} element{'s' if more > 1 else ''} connected; remove those first"
            )
        if at and self.net.on.get(at[0].id):  # the line that ends here stays, the bar goes
            if not self.editor.nodes[node_id].label:
                raise DrawError(
                    f"{name} is the end of {self._name(f'section:{at[0].id}')}; remove that instead"
                )
            self._do(UpdateNode(id=node_id, label=None))
        elif at:
            self._drop([at[0].id])
        else:
            self._do(RemoveNode(id=node_id))
        self.bars.pop(node_id, None)

    def _drop(self, sections: Sequence[str]) -> None:
        """Remove sections with what is on them, and the nodes nothing is connected to any more."""
        for section_id in sections:
            section = self.editor.sections[section_id]
            self._do(RemoveSection(id=section_id))
            for node in (section.from_node, section.to_node):
                if node != self.editor.head_node_id and not self.net.at.get(node):
                    self._do(RemoveNode(id=node))
                    self.bars.pop(node, None)


# --- helpers -----------------------------------------------------------------------------------------------------
def _key(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def _text(value: Any) -> str | None:
    if isinstance(value, int | float) and not isinstance(value, bool):
        value = f"{value:g}"
    return (value.strip()[:120] or None) if isinstance(value, str) else None


def _power(size: tuple[float, str | None] | None) -> tuple[float, str | None] | None:
    """The size of a load or a PV system: they store nothing, so "40 kWh" is how "40 kilowatts" was written."""
    return (size[0], "kW") if size and size[1] == "kWh" else size


def as_written(value: Any) -> str | None:
    """A name as it is written on the drawing. Speech has no capitals: "market square" becomes "Market Square"."""
    name = _text(value)
    if name is None or not name.islower():
        return name
    return " ".join(
        w if i and w in _SMALL_WORDS else w[:1].upper() + w[1:] for i, w in enumerate(name.split())
    )


def _same_kv(a: float | None, b: float | None) -> bool:
    return not a or not b or abs(a - b) / max(a, b) <= 0.15


def _shown(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    return number(value) if isinstance(value, int | float) else str(value)


def _property_meant(said: str | None, value: Any) -> str | None:
    """The property a change is about, from its name and the value ("make it 200 metres", "make it vertical"); None for
    one that has to be looked up among the device's settings."""
    word = re.sub(r"^(?:the|its)\s+", "", (said or "").strip().lower())
    known = _PROPERTIES.get(word)
    if known in (None, "rating", "state", "orientation") and (not word or known):
        text = str(value or "").strip().lower()
        read = quantity(value)
        if text in _TURNED:
            return "orientation"
        if text in _STATES:
            return "state"
        if read and read[1]:
            return "length" if read[1] == "m" else "rating"
    return known or (None if word else "rating")


def _find_property(props: Sequence[PropertyDef], said: str) -> PropertyDef | None:
    """The property a word names: its label or key, else the only setting that contains it."""
    word = _key(said)
    if not word:
        return None
    exact = next((p for p in props if word in (_key(p.label), _key(p.key))), None)
    loose = [p for p in props if word in _key(p.label) or _key(p.label) in word]
    settings = [p for p in loose if p.group == "setting"]
    return exact or (settings[0] if len(settings) == 1 else loose[0] if len(loose) == 1 else None)


def _setting_value(prop: PropertyDef, value: Any) -> Any:
    """The value in the property's type, or None when it cannot be read."""
    word = str(value).strip().lower()
    if prop.type == "boolean":
        if word in ("true", "yes", "on", "enabled", "enable"):
            return True
        return False if word in ("false", "no", "off", "disabled", "disable") else None
    if prop.type in ("number", "integer"):
        read = quantity(value)
        if read is None:
            return None
        return int(read[0]) if read[0].is_integer() else read[0]
    if prop.options is not None:
        return next((o for o in prop.options if _key(o) == _key(word)), None)
    return _text(value)
