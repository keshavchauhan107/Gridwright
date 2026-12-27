"""Targets the voice agent names, resolved by code against the feeder on screen (docs/voice-agent.md section 7).

The model describes what the user means ("the 630 kVA transformer", "the selected breaker", "TR-7", "all fuses",
"the second one"); it never supplies an id the app has not checked. :func:`resolve` looks the description up in the
active feeder's elements:

* one match: its ref;
* several: all of them with ``all``, the n-th with ``ordinal`` (drawing order), else a question built here, without
  a model call ("Which one: TR-7 or TR-9?");
* none: a plain message ("There is no 630 kVA transformer on this feeder").

What was drawn by voice in the conversation (:class:`Drawn`) comes before the rest of the feeder: right after two lines
were drawn, "it" is those lines when nothing else is selected, and "the second line" is the second of the two.

Elements are named by their ref, as validation findings and the map name them: ``<device type>:<id>``
(``transformer:TR-7``), ``node:<id>``, and ``section:<id>`` for a line or cable (a conductor is drawn as its section).
"""

from __future__ import annotations

import re
from collections.abc import Container, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from gridwright.domain.enums import DeviceType, EquipmentType
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.network import FeederNetwork
from gridwright.voice.context import ScreenContext, ScreenItem

# What the agent may call a kind, and the element kinds each word covers.
KIND_WORDS: dict[str, frozenset[str]] = {
    "transformer": frozenset({"transformer"}),
    "breaker": frozenset({"breaker"}),
    "switch": frozenset({"switch"}),
    "isolator": frozenset({"switch"}),
    "fuse": frozenset({"fuse"}),
    "recloser": frozenset({"recloser"}),
    "sectionalizer": frozenset({"sectionalizer"}),
    "capacitor": frozenset({"shunt_capacitor"}),
    "regulator": frozenset({"regulator"}),
    "load": frozenset({"spot_load"}),
    "pv": frozenset({"pv"}),
    "battery": frozenset({"bess"}),
    "generator": frozenset({"generator"}),
    "line": frozenset({"overhead_line", "cable"}),
    "cable": frozenset({"cable"}),
    "busbar": frozenset({"busbar"}),
    "node": frozenset({"node", "busbar"}),
}
KINDS: tuple[str, ...] = tuple(KIND_WORDS)
# What people call a kind, where that is more than its own name.
_CALLED = {
    "busbar": r"bus|busbar|bus bar",
    "line": r"line|conductor|span|overhead",
    "transformer": r"transformer|trafo|dt",
    "breaker": r"breaker|circuit breaker",
    "isolator": r"isolator|disconnector",
    "sectionalizer": r"sectionali[sz]er",
    "load": r"load|customer|consumer",
    "capacitor": r"capacitor|capacitor bank",
    "pv": r"pv|solar|photovoltaic|panel",
    "battery": r"battery|batterie|storage",
}
# Spoken names of the element kinds, for messages and questions.
KIND_NAMES = {
    "shunt_capacitor": "capacitor",
    "spot_load": "load",
    "bess": "battery",
    "overhead_line": "line",
    "cable": "cable",
    "sectionalizer": "sectionaliser",
    "pv": "PV system",
}
SPECIAL = ("selected", "last_added")
MAX_MATCHES = 50
MAX_LISTED = 5  # candidates named in a question
# The start of the feeder, which has no name on the diagram.
_HEAD_WORDS = frozenset(
    {"source", "substation", "grid", "head", "start", "beginning", "origin", "feederhead", "feederstart",
     "gridsource", "startofthefeeder", "beginningofthefeeder", "headofthefeeder"}
)  # fmt: skip
_FEEDER_WIDE = re.compile(r"\b(?:feeder|network|everywhere|whole|entire)\b", re.I)
_JUST_THESE = re.compile(
    r"\b(?:both|these|those|them|new|each)\b|\bthe (?:two|three|four|five|six|\d+)\b", re.I
)
_CONDUCTORS = frozenset({"overhead_line", "cable"})
_NORM = re.compile(r"[^a-z0-9]+")
_ARTICLES = frozenset({"the", "a", "an"})


def _norm(text: str | None) -> str:
    return _NORM.sub("", (text or "").lower())


def called(kind: str) -> str:
    """A pattern for the words that name ``kind``, in the singular."""
    return rf"(?:{_CALLED.get(kind, re.escape(kind))})"


def short(identifier: str) -> str:
    """An id without its feeder prefix, as the diagram names it and people say it: ``FDR01:DT1`` -> ``DT1``."""
    return identifier.rsplit(":", 1)[-1]


@dataclass(frozen=True)
class Element:
    """One thing on the feeder a target can name."""

    ref: str  # what UI actions name it by (see the module docstring)
    kind: str  # device type, or node / busbar
    id: str
    label: str | None = None
    rating_kva: float | None = None
    rating_a: float | None = None
    voltage_kv: float | None = None
    order: int = 0  # position in the network (drawing order)
    head: bool = False  # the node the feeder starts at

    @property
    def name(self) -> str:
        """How the element is called in a message: its label when it has one, else its id (without the feeder)."""
        return self.label or short(self.id)


def elements(net: FeederNetwork, library: EquipmentLibrary | None = None) -> list[Element]:
    """The feeder's devices and nodes as targets; ratings come from the equipment library records (a load's is its
    customers' kVA, a PV system's, battery's or generator's its own kVA or kW)."""
    out: list[Element] = []
    connected: dict[str, float] = {}
    for load in net.loads:
        connected[load.device_id] = connected.get(load.device_id, 0.0) + load.kva
    degree: dict[str, int] = {}
    for section in net.sections:
        for end in (section.from_node, section.to_node):
            degree[end] = degree.get(end, 0) + 1
    for order, node in enumerate(net.nodes):
        busbar = "bus" in (node.label or "").lower() or degree.get(node.id, 0) >= 3
        out.append(
            Element(
                f"node:{node.id}",
                "busbar" if busbar else "node",
                node.id,
                node.label,
                order=order,
                head=node.id == net.head_node_id,
            )
        )
    base = len(out)
    for order, device in enumerate(net.devices):
        kind = device.type.value
        equipment = None
        if library is not None and device.equipment_id:
            try:
                equipment = library.get(EquipmentType(kind), device.equipment_id)
            except ValueError:  # a device type with no equipment type of the same name
                equipment = None
        ref = f"section:{device.section_id}" if kind in _CONDUCTORS else f"{kind}:{device.id}"
        kva = equipment.rated_kva if equipment else None
        if device.type is DeviceType.SPOT_LOAD:
            kva = connected.get(device.id)
        elif device.type.is_der:
            kva = _positive(device.attributes.get("kva")) or _positive(device.attributes.get("kw"))
        out.append(
            Element(
                ref,
                kind,
                device.id,
                device.label,
                rating_kva=kva,
                rating_a=equipment.rated_current_a if equipment else None,
                voltage_kv=equipment.rated_kv if equipment else None,
                order=base + order,
            )
        )
    return out


@dataclass(frozen=True)
class Target:
    """What the model said the user means. Every field is optional; the more fields, the fewer matches."""

    which: str | None = None  # "selected" (it, this, its) or "last_added"
    id: str | None = None
    kind: str | None = None
    rating_kva: float | None = None
    rating_a: float | None = None
    label: str | None = None
    ordinal: int | None = None  # 1 = the first, -1 = the last
    all: bool = False
    ref: str | None = (
        None  # exactly this element: the app's own answer to its question, never the model's words
    )

    def describe(self) -> str:
        """The target in words, for messages: "630 kVA transformer", "breaker BRK-1"."""
        kind = self.kind or "element"
        parts = []
        if self.rating_kva is not None:
            parts.append(f"{_number(self.rating_kva)} kVA")
        if self.rating_a is not None:
            parts.append(f"{_number(self.rating_a)} A")
        parts.append(kind)
        if self.id:
            parts.append(self.id)
        if self.label:
            parts.append(f'"{self.label}"')
        return " ".join(parts)

    @property
    def described(self) -> bool:
        """Whether it says anything about the element besides "it" and its place in a row."""
        return bool(
            self.kind or self.id or self.label or self.rating_kva is not None or self.rating_a is not None
        )


def _number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def parse_target(raw: Any) -> Target | None:
    """The model's ``target`` argument (an object, or a bare word or id), or None when it is unusable."""
    if isinstance(raw, str):
        word = raw.strip()
        low = word.lower()
        if low in ("selected", "selection", "it", "this", "that", "its", "the selected one"):
            return Target(which="selected")
        if low in ("last_added", "last added", "the last one added"):
            return Target(which="last_added")
        return Target(id=word) if word else None
    if not isinstance(raw, dict):
        return None
    which = raw.get("which")
    kind = raw.get("kind")
    target = Target(
        which=which if which in SPECIAL else None,
        id=_text(raw.get("id")),
        kind=kind.lower() if isinstance(kind, str) and kind.lower() in KIND_WORDS else None,
        rating_kva=_positive(raw.get("rating_kva")),
        rating_a=_positive(raw.get("rating_a")),
        label=_text(raw.get("label")),
        ordinal=_ordinal(raw.get("ordinal")),
        all=raw.get("all") is True,
        ref=_text(raw.get("ref")),
    )
    if target == Target():
        return None
    return target


def _text(value: Any) -> str | None:
    return value.strip()[:120] or None if isinstance(value, str) else None


def _positive(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.replace(",", "").split()[0])
        except (ValueError, IndexError):
            return None
    return float(value) if isinstance(value, int | float) and value > 0 else None


def _ordinal(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    n = int(value)
    return n if n != 0 else None


@dataclass
class Resolution:
    refs: list[str] = field(default_factory=list)
    question: str | None = None  # several matched and the target did not say which: ask
    missing: str | None = None  # none matched: say so
    names: dict[str, str] = field(default_factory=dict)  # ref -> name, for the confirmation
    candidates: list[str] = field(
        default_factory=list
    )  # with a question: every element that matched, in order

    @property
    def ok(self) -> bool:
        return bool(self.refs)


@dataclass(frozen=True)
class Drawn:
    """What was drawn by voice in this conversation (refs)."""

    last: tuple[str, ...] = ()  # the last step, in the order drawn
    all: frozenset[str] = frozenset()  # every step so far
    stale: tuple[str, ...] = ()  # a selection from before the last step, which the browser may still report
    pointed: tuple[str, ...] = ()  # what was selected, zoomed to or opened by voice after that


def current(screen: ScreenContext, drawn: Drawn) -> list[str]:
    """What "it" means: what the user has selected, else what was pointed at by voice, else what was drawn last."""
    refs = selected_refs(screen)
    return refs if refs and tuple(refs) != drawn.stale else list(drawn.pointed or drawn.last)


def feeder_wide(target: Target, heard: str, *, adding: bool = False) -> bool:
    """Whether "all" means the whole feeder and not only what was just drawn: "all transformers" does, "both
    transformers" does not. When something is added to all of a kind ("a load on every line"), the new ones are meant,
    unless the feeder is named."""
    if not target.all:
        return False
    return bool(_FEEDER_WIDE.search(heard)) or (not adding and not _JUST_THESE.search(heard))


def resolve(
    target: Target,
    found: Sequence[Element],
    screen: ScreenContext,
    drawn: Drawn | None = None,
    *,
    whole: bool = False,
    limit: int | None = MAX_MATCHES,
) -> Resolution:
    """The elements ``target`` names among ``found`` (the active feeder's), using the screen for "selected".

    A description that is not an id or a name is looked up among what was drawn last, then among everything drawn in this
    conversation, then on the whole feeder; with ``whole`` only there (:func:`feeder_wide`). ``limit``: how many "all" may
    be (None: no limit)."""
    if not screen.active_feeder and not found:
        return Resolution(missing="Open a feeder first")
    drawn = drawn or Drawn()
    by_ref = {e.ref: e for e in found}
    if target.ref is not None:
        element = by_ref.get(target.ref)
        return _chosen([element]) if element else Resolution(missing="That element is gone")
    if target.which is not None:
        refs = list(drawn.last) if target.which == "last_added" else current(screen, drawn)
        fitting = [by_ref[r] for r in refs if r in by_ref and _fits(by_ref[r], target)]
        if fitting and target.ordinal is not None:
            return _narrow(fitting, target, limit) or _too_few(fitting, target)
        if fitting and target.described:
            return _chosen(fitting)
        if not target.described:
            if not refs:
                nothing = "Nothing is selected" if target.which == "selected" else "Nothing was added yet"
                return Resolution(missing=nothing)
            return Resolution(
                refs=refs, names={r: by_ref[r].name if r in by_ref else r.split(":", 1)[-1] for r in refs}
            )
        # "the selected breaker" with no breaker selected, or a model that added which=selected to a description
        # ("the 630 kVA transformer"): the description alone
        target = replace(target, which=None)
    if not whole and target.id is None and target.label is None:
        for pool in (drawn.last, drawn.all):
            if (among := _matches(found, target, pool)) and (result := _narrow(among, target, limit)):
                return result
    matches = _matches(found, target)
    if not matches and target.id:  # an id said loosely ("TR 7" for TR-7) or a label said as an id
        key = _norm(target.id)
        loose = target.kind in (
            None,
            "node",
        )  # "node TR-2": the id says which element, whatever the kind word
        matches = [
            e
            for e in found
            if key in (_norm(e.id), _norm(short(e.id)), _norm(e.label)) and (loose or _kind_ok(e, target))
        ]
        matches.sort(key=lambda e: e.order)
    if not matches and target.kind and (number := _number_of(target.id)) is not None:
        # "the fuse V9" for FU-9: the letters were misheard; its kind and its number tell which one, when there is only one
        alike = [e for e in found if _kind_ok(e, target) and _number_of(short(e.id)) == number]
        matches = alike if len(alike) == 1 else []
    if not matches and (plainer := _without_kind(target)) is not None:
        return resolve(plainer, found, screen, drawn, whole=whole, limit=limit)
    if not matches and _norm(target.id or target.label) in _HEAD_WORDS:
        matches = [e for e in found if e.head]
    if not matches:
        return Resolution(missing=f"There is no {target.describe()} on this feeder")
    return _narrow(matches, target, limit) or _too_few(matches, target)


def _without_kind(target: Target) -> Target | None:
    """The target with the kind taken out of its name: "school road transformer" is the transformer "school road", and "the
    breaker" is a breaker."""
    words = [w for w in (target.label or target.id or "").split() if w.lower() not in _ARTICLES]
    kind = words[-1].lower() if words else ""
    if kind not in KIND_WORDS or target.kind not in (None, kind):
        return None
    return replace(target, id=None, label=" ".join(words[:-1]) or None, kind=kind)


def _number_of(identifier: str | None) -> int | None:
    """The one number in an id ("FU-9"); None when it has none, or several."""
    numbers = re.findall(r"\d+", identifier or "")
    return int(numbers[0]) if len(numbers) == 1 else None


def _matches(found: Sequence[Element], target: Target, pool: Container[str] | None = None) -> list[Element]:
    fitting = [e for e in found if (pool is None or e.ref in pool) and _fits(e, target)]
    return sorted(fitting, key=lambda e: e.order)


def _narrow(matches: Sequence[Element], target: Target, limit: int | None = MAX_MATCHES) -> Resolution | None:
    """One, all or the n-th of the matches, or the question which one; None when there is no n-th."""
    if target.ordinal is not None:
        index = target.ordinal - 1 if target.ordinal > 0 else len(matches) + target.ordinal
        return _chosen([matches[index]]) if 0 <= index < len(matches) else None
    if len(matches) == 1 or target.all:
        return _chosen(matches[:limit])
    listed = [m.name for m in matches[:MAX_LISTED]]
    options = f"{', '.join(listed[:-1])} or {listed[-1]}"
    if more := len(matches) - len(listed):
        options += f" (and {more} more)"
    return Resolution(
        question=f"Which one: {options}?",
        names={m.ref: m.name for m in matches[:MAX_LISTED]},
        candidates=[m.ref for m in matches],
    )


def _chosen(matches: Sequence[Element]) -> Resolution:
    return Resolution(refs=[m.ref for m in matches], names={m.ref: m.name for m in matches})


def _too_few(matches: Sequence[Element], target: Target) -> Resolution:
    return Resolution(missing=f"There are only {len(matches)} of the {target.describe()} on this feeder")


def _kind_ok(element: Element, target: Target) -> bool:
    return target.kind is None or element.kind in KIND_WORDS[target.kind]


def _fits(element: Element, target: Target) -> bool:
    if not _kind_ok(element, target):
        return False
    if target.rating_kva is not None and not _same(element.rating_kva, target.rating_kva):
        return False
    if target.rating_a is not None and not _same(element.rating_a, target.rating_a):
        return False
    if target.id is not None and _norm(target.id) not in (_norm(element.id), _norm(short(element.id))):
        return False
    if target.label is not None:
        words = [w for w in re.split(r"\s+", target.label.lower()) if w]
        haystack = f"{element.label or ''} {element.id}".lower()
        if not all(w in haystack for w in words):
            return False
    return True


def _same(value: float | None, wanted: float) -> bool:
    return value is not None and abs(value - wanted) <= max(0.5, 0.005 * wanted)


def selected_refs(screen: ScreenContext) -> list[str]:
    """What the browser says is selected, as refs."""
    refs: list[str] = []
    if screen.selected is not None:
        refs.append(_ref_of(screen.selected.type, screen.selected.id))
    for item in screen.selection or []:
        ref = _ref_of(item.type, item.id)
        if ref not in refs:
            refs.append(ref)
    return refs


def with_selected(screen: ScreenContext, refs: Sequence[str]) -> ScreenContext:
    """The screen with ``refs`` as its selection."""
    items = [ScreenItem(type=ref.split(":", 1)[0], id=ref.split(":", 1)[-1]) for ref in refs]
    return screen.model_copy(update={"selected": None, "selection": items})


def _ref_of(kind: str | None, id_: str) -> str:
    """A screen item as a ref: ``<type>:<id>``; an id that already is a ref, or has no type, stays as it is."""
    if (":" in id_ and id_.split(":", 1)[0] in ("node", "section")) or not kind:
        return id_
    return f"{kind}:{id_}"
