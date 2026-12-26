"""Targets the voice agent names, resolved by code against the feeder on screen (docs/voice-agent.md section 7).

The model describes what the user means ("the 630 kVA transformer", "the selected breaker", "TR-7", "all fuses",
"the second one"); it never supplies an id the app has not checked. :func:`resolve` looks the description up in the
active feeder's elements:

* one match: its ref;
* several: all of them with ``all``, the n-th with ``ordinal`` (drawing order), else a question built here, without
  a model call ("Which one: TR-7 or TR-9?");
* none: a plain message ("There is no 630 kVA transformer on this feeder").

Elements are named by their ref, as validation findings and the map name them: ``<device type>:<id>``
(``transformer:TR-7``), ``node:<id>``, and ``section:<id>`` for a line or cable (a conductor is drawn as its section).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from gridwright.domain.enums import EquipmentType
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.network import FeederNetwork
from gridwright.voice.context import ScreenContext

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
_CONDUCTORS = frozenset({"overhead_line", "cable"})
_NORM = re.compile(r"[^a-z0-9]+")


def _norm(text: str | None) -> str:
    return _NORM.sub("", (text or "").lower())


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

    @property
    def name(self) -> str:
        """How the element is called in a message: its label when it has one, else its id."""
        return self.label or self.id


def elements(net: FeederNetwork, library: EquipmentLibrary | None = None) -> list[Element]:
    """The feeder's devices and nodes as targets; ratings come from the equipment library records."""
    out: list[Element] = []
    degree: dict[str, int] = {}
    for section in net.sections:
        for end in (section.from_node, section.to_node):
            degree[end] = degree.get(end, 0) + 1
    for order, node in enumerate(net.nodes):
        busbar = "bus" in (node.label or "").lower() or degree.get(node.id, 0) >= 3
        out.append(
            Element(f"node:{node.id}", "busbar" if busbar else "node", node.id, node.label, order=order)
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
        out.append(
            Element(
                ref,
                kind,
                device.id,
                device.label,
                rating_kva=equipment.rated_kva if equipment else None,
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

    @property
    def ok(self) -> bool:
        return bool(self.refs)


def resolve(
    target: Target,
    found: Sequence[Element],
    screen: ScreenContext,
    last_added: Iterable[str] = (),
) -> Resolution:
    """The elements ``target`` names among ``found`` (the active feeder's), using the screen for "selected"."""
    if not screen.active_feeder and not found:
        return Resolution(missing="Open a feeder first")
    by_ref = {e.ref: e for e in found}
    described = (
        target.kind
        or target.id
        or target.label
        or target.rating_kva is not None
        or target.rating_a is not None
    )
    if target.which == "selected":
        refs = _selected_refs(screen)
        if described:
            # "the selected breaker", or a model that added which=selected to a description ("the 630 kVA
            # transformer" with nothing selected): what is selected and fits, else the description alone
            fitting = [r for r in refs if r in by_ref and _fits(by_ref[r], target)]
            if fitting:
                return Resolution(refs=fitting, names={r: by_ref[r].name for r in fitting})
            target = replace(target, which=None)
        elif not refs:
            return Resolution(missing="Nothing is selected")
        else:
            return Resolution(
                refs=refs, names={r: by_ref[r].name if r in by_ref else r.split(":", 1)[-1] for r in refs}
            )
    if target.which == "last_added":
        refs = [r for r in last_added if r in by_ref] or list(last_added)
        if not refs:
            return Resolution(missing="Nothing was added yet")
        return Resolution(refs=refs, names={r: by_ref[r].name if r in by_ref else r for r in refs})
    matches = [e for e in found if _fits(e, target)]
    if target.id and not matches:  # an id said loosely ("TR 7" for TR-7) or a label said as an id
        key = _norm(target.id)
        loose = target.kind in (
            None,
            "node",
        )  # "node TR-2": the id says which element, whatever the kind word
        matches = [
            e for e in found if key in (_norm(e.id), _norm(e.label)) and (loose or _kind_ok(e, target))
        ]
    matches.sort(key=lambda e: e.order)
    if target.ordinal is not None and matches:
        count = len(matches)
        index = target.ordinal - 1 if target.ordinal > 0 else count + target.ordinal
        if not 0 <= index < count:
            return Resolution(missing=f"There are only {count} of the {target.describe()} on this feeder")
        matches = [matches[index]]
    if not matches:
        return Resolution(missing=f"There is no {target.describe()} on this feeder")
    if len(matches) > 1 and not target.all:
        listed = [m.name for m in matches[:MAX_LISTED]]
        more = len(matches) - len(listed)
        options = ", ".join(listed[:-1]) + (f" or {listed[-1]}" if len(listed) > 1 else listed[0])
        if more:
            options += f" (and {more} more)"
        return Resolution(
            question=f"Which one: {options}?", names={m.ref: m.name for m in matches[:MAX_LISTED]}
        )
    chosen = matches[:MAX_MATCHES]
    return Resolution(refs=[m.ref for m in chosen], names={m.ref: m.name for m in chosen})


def _kind_ok(element: Element, target: Target) -> bool:
    return target.kind is None or element.kind in KIND_WORDS[target.kind]


def _fits(element: Element, target: Target) -> bool:
    if not _kind_ok(element, target):
        return False
    if target.rating_kva is not None and not _same(element.rating_kva, target.rating_kva):
        return False
    if target.rating_a is not None and not _same(element.rating_a, target.rating_a):
        return False
    if target.id is not None and _norm(target.id) != _norm(element.id):
        return False
    if target.label is not None:
        words = [w for w in re.split(r"\s+", target.label.lower()) if w]
        haystack = f"{element.label or ''} {element.id}".lower()
        if not all(w in haystack for w in words):
            return False
    return True


def _same(value: float | None, wanted: float) -> bool:
    return value is not None and abs(value - wanted) <= max(0.5, 0.005 * wanted)


def _selected_refs(screen: ScreenContext) -> list[str]:
    refs: list[str] = []
    if screen.selected is not None:
        refs.append(_ref_of(screen.selected.type, screen.selected.id))
    for item in screen.selection or []:
        ref = _ref_of(item.type, item.id)
        if ref not in refs:
            refs.append(ref)
    return refs


def _ref_of(kind: str | None, id_: str) -> str:
    """A screen item as a ref: ``<type>:<id>``; an id that already is a ref, or has no type, stays as it is."""
    if (":" in id_ and id_.split(":", 1)[0] in ("node", "section")) or not kind:
        return id_
    return f"{kind}:{id_}"
