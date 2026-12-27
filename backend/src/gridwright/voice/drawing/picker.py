"""Which library record new equipment gets when it is drawn by voice (docs/voice-agent.md section 8).

In this order: the rating or type that was said; what the network calls for (the conductor a line goes on from, a line that
carries the transformer feeding it, a fuse that fits the transformer it protects); what the feeder uses most; the utility's
usual one; the only one there is. When none of these settles it the user is asked. A rating the library does not have is a
question too, never the nearest one, and equipment for another voltage comes with a warning the user has to accept.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from gridwright.domain.enums import DeviceType, EquipmentType, Phase
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.network import Device
from gridwright.voice.drawing.amounts import article, listed, number, quantity, rated_in, same_size
from gridwright.voice.drawing.errors import DrawError, QuestionError
from gridwright.voice.drawing.topology import Topology
from gridwright.voice.selectors import KIND_NAMES, KIND_WORDS, short

# What can be drawn, by the word the agent uses. A busbar is a node of the network, the rest are devices.
DEVICE_OF: dict[str, DeviceType] = {
    "line": DeviceType.OVERHEAD_LINE,  # or a cable: what the feeder goes on with
    "cable": DeviceType.CABLE,
    "transformer": DeviceType.TRANSFORMER,
    "breaker": DeviceType.BREAKER,
    "switch": DeviceType.SWITCH,
    "isolator": DeviceType.SWITCH,
    "fuse": DeviceType.FUSE,
    "recloser": DeviceType.RECLOSER,
    "sectionalizer": DeviceType.SECTIONALIZER,
    "regulator": DeviceType.REGULATOR,
    "capacitor": DeviceType.SHUNT_CAPACITOR,
    "load": DeviceType.SPOT_LOAD,
    "pv": DeviceType.PV,
    "battery": DeviceType.BESS,
    "generator": DeviceType.GENERATOR,
}
VOLTAGE_TOLERANCE = 0.15
MOST_LISTED = 5  # ratings named in a question; with more, only the range
# Words about equipment that no library record is named by.
_EXTRA = frozenset(
    re.findall(
        r"\w+",
        "a an the of with type kind model one new normal standard usual conductor cable line wire overhead "
        "underground transformer distribution power circuit breaker switch switchgear fuse link recloser regulator "
        "capacitor bank isolator disconnector sectionaliser sectionalizer kva mva kv kw kvar amp amps ampere "
        "amperes rated rating phase",
    )
)
_WORDS = (
    (re.compile(r"\b(?:three|3)[\s-]*phase\b"), "3p"),
    (re.compile(r"\b(?:two|2)[\s-]*phase\b"), "2p"),
    (re.compile(r"\b(?:single|one|1)[\s-]*phase\b"), "1p"),
    (re.compile(r"\balumini?um\b"), "al"),
    (re.compile(r"\bcopper\b"), "cu"),
    (
        re.compile(
            r"(\d+(?:\.\d+)?)\s*(?:(?:sq|square)\.?(?:\s*(?:mm|millimet(?:re|er)s?))?|mm\s*(?:2|\N{SUPERSCRIPT TWO}|sq)?)(?![a-z0-9])"
        ),
        r"\1mm2",
    ),
    (re.compile(r"(\d+(?:/0)?)\s*awg\b"), r"\1awg"),
)
_WORD = re.compile(r"[a-z0-9][a-z0-9/.]*")
# A word that can tell types apart when it is only heard: "copper" (cu), "3p", "xlpe", "break"; not "oh", "s" or "10".
_TELLING = re.compile(r"al|cu|\dp|(?=.*[a-z]).{3,}")
_CROSS_SECTION = re.compile(r"mm|\bsq|square|awg|mcm|kcmil|/0", re.I)
_CABLE = re.compile(r"\b(?:underground|cables?)\b", re.I)
_OVERHEAD = re.compile(r"\boverhead\b", re.I)
_ISOLATORS = re.compile(r"knife|disconnect|isolat", re.I)


@dataclass(frozen=True)
class Want:
    """What was said about the equipment: a size with its unit ("630 kVA"), a type ("4/0 AWG"), and the words heard."""

    rating: Any = None
    type: str | None = None
    heard: str = ""


@dataclass(frozen=True)
class Pick:
    record: Equipment
    why: str = ""  # why this one, when the user did not say ("this feeder's usual one")
    warning: str = ""  # it is not made for the voltage there


def kind_name(kind: str) -> str:
    return KIND_NAMES.get(kind, kind)


def rated(e: Equipment) -> float | None:
    """The size a record is chosen by, in :func:`~gridwright.voice.drawing.amounts.rated_in` its unit."""
    if e.type is EquipmentType.TRANSFORMER:
        return e.rated_kva
    if e.type is EquipmentType.SHUNT_CAPACITOR:
        kvar = e.params.get("kvar", e.rated_kva)
        return float(kvar) if isinstance(kvar, int | float) and not isinstance(kvar, bool) else None
    return e.rated_current_a


def size_text(e: Equipment) -> str:
    """ "75 kVA", or the record's name when it has no size."""
    size = rated(e)
    return f"{number(size)} {rated_in(DeviceType(e.type.value))}" if size else e.id


def in_unit(dtype: DeviceType, size: tuple[float, str | None], missing: str = "rating") -> float:
    """A size in the unit this type is rated in. Another unit is a question, not a conversion (but a load may be given
    in kW, and a PV system in kVA)."""
    value, unit = size
    own, name = rated_in(dtype), kind_name(dtype.value)
    alike = {unit, own} <= {"kVA", "kW"} and dtype is not DeviceType.TRANSFORMER
    if unit is not None and unit != own and not alike:
        raise QuestionError(f"{article(name).capitalize()} is rated in {own}. What rating?", missing)
    if value <= 0:
        raise QuestionError(f"What rating should the {name} have, in {own}?", missing)
    return value


class Picker:
    """Chooses equipment from the library for a place in the network."""

    def __init__(
        self,
        library: EquipmentLibrary,
        *,
        typical: Sequence[str] = (),
        fuse_window: tuple[float, float] = (1.5, 3.0),
    ) -> None:
        self.library = library
        self.typical = tuple(typical)  # the utility's usual records, the most usual first
        self.fuse_window = fuse_window  # a fuse's rating over the full-load current it protects

    # ------------------------------------------------------------------ new equipment
    def new(
        self, net: Topology, kind: str, node: str, want: Want, *, protects: Equipment | None = None
    ) -> Pick:
        """The record for new equipment of ``kind`` at ``node``; ``protects``: the transformer a fuse is for."""
        kv, phase = net.supply(node)
        dtypes = self._types(net, kind, node, want)
        among, warning = self._for_voltage(net, kind, dtypes, kv, phase)
        if kind == "isolator":
            among = [e for e in among if _ISOLATORS.search(e.id)] or among
        size, words = _said(want)
        why = ""
        if words:
            named = [e for e in among if _named(e.id, words)]
            if not named and size is None:
                raise QuestionError(
                    f'I could not find "{want.type or want.rating}" in the library. '
                    f"Which one: {_types_listed(among)}?",
                    "type",
                )
            why = "" if named else f'the library has no "{want.type}"'
            among = named or among
        elif size is None:
            among = _as_heard(among, want.heard) or among
        # the ones with as many phases as the line first; others (a single-phase transformer) when they are asked for
        full = [e for e in among if e.phases in (None, phase.size)] or among
        if size is not None:
            value = in_unit(dtypes[0], size)
            fitting = [e for e in full if same_size(rated(e), value)] or [
                e for e in among if same_size(rated(e), value)
            ]
            if not fitting:
                raise QuestionError(self._no_such(kind, dtypes[0], value, kv, full), "rating")
            return Pick((self.usual(net, fitting) or Pick(fitting[0])).record, why, warning)
        usual = (
            self._called_for(net, dtypes, node, full, protects)
            or self.usual(net, [e for e in full if e.type.value == dtypes[0].value] or full)
        )  # fmt: skip
        if usual is None:
            raise QuestionError(f"What rating of {kind_name(kind)}: {self.choices(full)}?", "rating")
        return Pick(usual.record, "" if words else usual.why, warning)

    def _types(self, net: Topology, kind: str, node: str, want: Want) -> list[DeviceType]:
        """The device types a kind can be, the likeliest first: a "line" goes on as the overhead line or cable before it,
        else as most of the feeder is built."""
        if kind != "line":
            return [DEVICE_OF[kind]]
        words = f"{want.type or ''} {want.heard}"
        if _OVERHEAD.search(words):
            return [DeviceType.OVERHEAD_LINE]
        if _CABLE.search(words):
            return [DeviceType.CABLE]
        built = Counter(d.type for on in net.on.values() for d in on if d.type.is_conductor)
        first = DeviceType.CABLE if built[DeviceType.CABLE] > built[DeviceType.OVERHEAD_LINE] else None
        for section_id, _ in net.path(node):
            before = next((d.type for d in net.on.get(section_id, ()) if d.type.is_conductor), None)
            if before is not None:
                first = before
                break
        order = [DeviceType.OVERHEAD_LINE, DeviceType.CABLE]
        return order[::-1] if first is DeviceType.CABLE else order

    def _for_voltage(
        self, net: Topology, kind: str, dtypes: Sequence[DeviceType], kv: float | None, phase: Phase
    ) -> tuple[list[Equipment], str]:
        """The records that fit a voltage and phases; when there are none, those of the feeder's own voltage (or the
        nearest one) and a warning."""
        name = kind_name(kind)
        if among := self._records(dtypes, kv, phase):
            return among, ""
        anywhere = self._records(dtypes, None, phase)
        if not anywhere:
            fewer = self._records(dtypes, None, Phase.ABC)
            raise DrawError(f"The library has no {name}{f' for {phase.value} lines' if fewer else ''}")
        near = [e for e in anywhere if _fits_voltage(e, net.nominal_kv)]
        if not near:
            level = min((v for e in anywhere if (v := _level(e))), key=lambda v: abs(v - (kv or v)))
            near = [e for e in anywhere if _level(e) == level]
        level = max(_level(e) or 0.0 for e in near)
        return near, f"The library has no {name} for {number(kv or 0)} kV, only for {number(level)} kV"

    def _records(self, dtypes: Sequence[DeviceType], kv: float | None, phase: Phase) -> list[Equipment]:
        found = [
            e
            for dtype in dtypes
            for e in self.library.of_type(EquipmentType(dtype.value))
            if _usable(e) and _fits_voltage(e, kv) and (e.phases or 1) <= phase.size
        ]
        return sorted(found, key=lambda e: (rated(e) or 0.0, e.id))

    def _called_for(
        self,
        net: Topology,
        dtypes: Sequence[DeviceType],
        node: str,
        among: Sequence[Equipment],
        protects: Equipment | None,
    ) -> Pick | None:
        """What the network itself asks for: a line goes on with the conductor before it, or carries the transformer that
        feeds it; a fuse fits the transformer it protects."""
        if dtypes[0].is_conductor:
            known = {(e.type.value, e.id): e for e in among}
            for section_id, _ in net.path(node):
                on = net.on.get(section_id, ())
                if any(d.type is DeviceType.TRANSFORMER for d in on):
                    break
                for d in on:
                    if d.type.is_conductor and (same := known.get((d.type.value, d.equipment_id or ""))):
                        return Pick(same)
            if fed := net.transformer_before(node):
                return self._to_carry(*fed, [e for e in among if e.type.value == dtypes[0].value] or among)
        if dtypes[0] is DeviceType.FUSE and protects and (full := protects.primary_full_load_current_a()):
            low, high = (full * r for r in self.fuse_window)
            fitting = [e for e in among if low <= (rated(e) or 0.0) <= high]
            if fitting:
                return Pick(
                    min(fitting, key=lambda e: abs((rated(e) or 0.0) - 2 * full)), "sized for the transformer"
                )
        return None

    def _to_carry(self, device: Device, record: Equipment, among: Sequence[Equipment]) -> Pick | None:
        """The smallest conductor that carries the transformer's full load on its low-voltage side."""
        low = record.params.get("secondary_kv")
        if not record.rated_kva or not isinstance(low, int | float) or low <= 0:
            return None
        amps = record.rated_kva / (low if record.phases == 1 else math.sqrt(3) * low)
        name = device.label or short(device.id)
        enough = [e for e in among if (rated(e) or 0.0) >= amps]
        if enough:
            return Pick(enough[0], f"sized for {name}")
        return Pick(among[-1], f"the largest there is; {name} can feed {number(round(amps))} A")

    def usual(self, net: Topology, among: Sequence[Equipment]) -> Pick | None:
        """What the feeder uses most, else the utility's usual one, else the only one."""
        used = Counter((d.type.value, d.equipment_id) for on in net.on.values() for d in on)
        most = max(among, key=lambda e: used[(e.type.value, e.id)], default=None)
        if most is not None and used[(most.type.value, most.id)]:
            return Pick(most, "this feeder's usual one")
        known = {e.id: e for e in among}
        for name in self.typical:
            if name in known:
                return Pick(known[name], "the usual one")
        return Pick(among[0], "the only one in the library") if len(among) == 1 else None

    # ------------------------------------------------------------------ another size or type
    def other(self, net: Topology, device: Device, value: Any, *, by_type: bool = False) -> Equipment:
        """The record a device gets when its rating (or, with ``by_type``, its type) is changed to ``value``: the same
        voltages and phases as now."""
        record = net.record(device)
        near = net.near_end(net.sections[device.section_id])
        kv, phase = net.supply(near)
        among = self._records([device.type], kv, phase) or self._records([device.type], None, phase)
        if record is not None:
            sides = ("primary_kv", "secondary_kv")
            alike = [
                e
                for e in among
                if e.phases == record.phases and all(e.params.get(s) == record.params.get(s) for s in sides)
            ]
            among = alike or among
        name = kind_name(device.type.value)
        size, words = _said(Want(type=value if isinstance(value, str) else None) if by_type else Want(value))
        if by_type and size is None and not words:
            size = quantity(value)
        if words:
            fitting = [e for e in among if _named(e.id, words)]
            if not fitting:
                raise QuestionError(
                    f'I could not find "{value}" in the library. Which one: {_types_listed(among)}?', "value"
                )
        elif size is not None:
            wanted = in_unit(device.type, size, "value")
            fitting = [e for e in among if same_size(rated(e), wanted)]
            if not fitting:
                raise QuestionError(self._no_such(name, device.type, wanted, kv, among), "value")
        else:
            raise QuestionError(f"To what rating: {self.choices(among)}?", "value")
        return (self.usual(net, fitting) or Pick(fitting[0])).record

    # ------------------------------------------------------------------ texts
    def choices(self, among: Sequence[Equipment]) -> str:
        """The ratings to choose from: "45, 75 or 150 kVA", or the range when there are many."""
        sizes = sorted({r for e in among if (r := rated(e))})
        if not sizes:
            return _types_listed(among)
        unit = rated_in(DeviceType(among[0].type.value))
        if len(sizes) > MOST_LISTED:
            return f"from {number(sizes[0])} to {number(sizes[-1])} {unit}"
        return f"{listed([number(s) for s in sizes], 'or')} {unit}"

    def _no_such(
        self, kind: str, dtype: DeviceType, value: float, kv: float | None, among: Sequence[Equipment]
    ) -> str:
        """ "The library has no 80 kVA transformer for 13.8 kV. 75 or 112.5 kVA?" """
        nearest = sorted({r for e in among if (r := rated(e))}, key=lambda r: abs(r - value))[:2]
        unit = rated_in(dtype)
        level = f" for {number(kv)} kV" if kv and dtype is not DeviceType.SPOT_LOAD else ""
        options = f"{listed([number(r) for r in sorted(nearest)], 'or')} {unit}"
        return f"The library has no {number(value)} {unit} {kind_name(kind)}{level}. {options}?"


def phases_for(net: Topology, record: Equipment | None, node: str) -> Phase:
    """The phases of the section new equipment gets: those of the supply, or for equipment with fewer phases (a
    single-phase transformer) the ones that carry the least so far."""
    kv, phase = net.supply(node)
    need = (record.phases if record else None) or phase.size
    if record is not None and record.type is EquipmentType.TRANSFORMER and need == 1 and kv:
        high = record.params.get("primary_kv")
        if isinstance(high, int | float) and abs(high - kv) / kv <= VOLTAGE_TOLERANCE:
            need = 2  # connected between two phases
    if need >= phase.size:
        return phase
    carried: Counter[str] = Counter()
    for section_id, on in net.on.items():
        letters = net.sections[section_id].phase.conductors
        if len(letters) == 1:
            for d in on:
                if d.type is DeviceType.TRANSFORMER and (own := net.record(d)):
                    carried[next(iter(letters))] += round(own.rated_kva or 0)
    order = sorted(phase.conductors, key=lambda p: (carried[p], p))
    return Phase.from_conductors(set(order[:need]))


def _usable(e: Equipment) -> bool:
    """Fit for new equipment: no placeholder, no assumed record, no busbar jumper, and with a rating."""
    return (
        not e.is_placeholder
        and not e.params.get("assumed")
        and "BUSBAR" not in e.id.upper()
        and bool(rated(e))
    )


def _level(e: Equipment) -> float | None:
    """The voltage a record is made for: a transformer's primary, else its rated voltage (None: any)."""
    kv = e.params.get("primary_kv", e.rated_kv) if e.type is EquipmentType.TRANSFORMER else e.rated_kv
    return float(kv) if isinstance(kv, int | float) and kv > 0 else None


def _fits_voltage(e: Equipment, kv: float | None) -> bool:
    level = _level(e)
    if not kv or level is None:
        return True
    # single-phase equipment is named by the voltage between phases or to neutral
    levels = (kv, kv / math.sqrt(3)) if (e.phases or 1) == 1 else (kv,)
    return any(abs(level - v) / v <= VOLTAGE_TOLERANCE for v in levels)


def _said(want: Want) -> tuple[tuple[float, str | None] | None, list[str]]:
    """The size and the type words in what was said; a cross-section ("95 square mm", "4/0") is a type, not a size."""
    size = quantity(want.rating)
    text = want.type or ""
    if isinstance(want.rating, str) and (_CROSS_SECTION.search(want.rating) or size is None):
        text, size = f"{text} {want.rating}", None
    return size, _type_words(text)


def _plain(text: str) -> str:
    text = text.lower()
    for pattern, word in _WORDS:
        text = pattern.sub(word, text)
    return text


def _type_words(said: str) -> list[str]:
    return [w for w in _WORD.findall(_plain(said)) if w.rstrip(".") not in _EXTRA]


def _named(record_id: str, words: Sequence[str]) -> bool:
    """Whether a record's name holds every word ("4/0awg", "al"), as a whole token: 5H is not in FUSE_15H."""
    name = _plain(record_id.replace("_", " "))
    for word in words:
        area = word.removesuffix("mm2")
        pattern = (
            rf"{re.escape(area)}(?:mm2)?(?![a-z0-9/.])" if area != word else rf"{re.escape(word)}(?![0-9/.])"
        )
        if not re.search(rf"(?<![a-z0-9.]){pattern}", name):
            return False
    return True


def _as_heard(among: Sequence[Equipment], heard: str) -> list[Equipment]:
    """The records a word of the sentence singles out, when the model passed no type ("a load break switch")."""
    said = {w for w in _type_words(heard) if _TELLING.fullmatch(w)} - KIND_WORDS.keys()
    fitting = [e for e in among if said & set(_WORD.findall(_plain(e.id.replace("_", " "))))]
    return fitting if len(fitting) < len(among) else []


def _types_listed(among: Sequence[Equipment]) -> str:
    names = [e.id for e in among[:4]]
    more = len(among) - len(names)
    return listed(names, "or") + (f" (and {more} more)" if more else "")
