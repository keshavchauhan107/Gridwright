"""What the app can say about the elements of a feeder (docs/voice-agent.md section 6): the answer to ``find``, and to "what
is this?" when no model is asked.

Everything is read off the network and the equipment library by code, in the names and units people use. The model only
puts it into a sentence; :func:`invented` holds that sentence against what it was given, so that the app never says a
figure it does not have.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Sequence
from functools import cached_property
from typing import Any

from gridwright.domain.commands import Editor
from gridwright.domain.enums import DeviceLocation, DeviceType
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.graph import NetworkGraph
from gridwright.domain.network import Device, FeederNetwork, Section
from gridwright.voice.drawing.amounts import SIZE, listed, number, numbers, plural, sizes
from gridwright.voice.drawing.picker import kind_name, rated, size_text
from gridwright.voice.drawing.topology import Topology
from gridwright.voice.selectors import Element, elements, short
from gridwright.voice.slots import letters, names_in

Fact = dict[str, Any]
IN_FULL = 4  # up to this many elements are given with all that is known of them
SELECTED_IN_FULL = 2  # of what is selected: that goes with every request
LISTED = 14  # longer lists: the largest ones, the smallest, and how many of each size
NEIGHBOURS = 6
SIZES = 10
RESULT_MAX = 1500  # characters of one result the model gets
TOLD_MAX = 500  # characters of what is said by code
ROUNDED = 0.025  # "about 2 km" for 2,040 m
_SHUNTS = frozenset(
    {DeviceType.SHUNT_CAPACITOR, DeviceType.SPOT_LOAD, DeviceType.PV, DeviceType.BESS, DeviceType.GENERATOR}
)
# "What is this?": the element on screen, asked for in the plainest words.
_THIS = r"(?:this|that|it|the selected (?:one|element|device)|the selection)"
_ABOUT_IT = re.compile(
    rf"(?:so |and |ok |okay |please )*(?:what(?:'s| is| am i looking at)(?: exactly)?(?: {_THIS})?(?: (?:here|exactly|selected))?"
    rf"|(?:tell me |say )?what {_THIS} is|tell me (?:something |more )?about {_THIS}(?: one)?|describe {_THIS}(?: one)?)"
    r"(?: please)?",
    re.I,
)


class Facts:
    """A snapshot of one feeder: its elements, and what is known of them."""

    def __init__(
        self,
        net: FeederNetwork,
        library: EquipmentLibrary,
        *,
        name: str | None = None,
        nominal_kv: float | None = None,
    ) -> None:
        self.net, self.library = net, library
        self.name = name or net.feeder_code
        self.nominal_kv = nominal_kv or (net.source.kvll if net.source else None)
        self.elements = elements(net, library)

    @cached_property
    def _editor(self) -> Editor:
        return Editor(self.net)

    @cached_property
    def _topology(self) -> Topology:
        return Topology(self._editor, self.library, self.nominal_kv)

    @cached_property
    def _supplied(self) -> set[str]:
        return NetworkGraph(self.net).energised_nodes

    # ------------------------------------------------------------------ results
    def about(self, refs: Sequence[str]) -> Fact | None:
        """What is known of the elements on screen that ``refs`` name: one in full, or the list; None without any."""
        found = [e for e in self.elements if e.ref in refs]
        if len(found) == 1:
            return self.one(found[0])
        return self.of(found, full=SELECTED_IN_FULL) if found else None

    def of(self, found: Sequence[Element], *, full: int = IN_FULL) -> Fact:
        """What a lookup found: each element in full, or the list of many, the largest first."""
        if len(found) <= full:
            result: Fact = {"found": len(found), "elements": [self.one(e) for e in found]}
            return result | (self._together(found) if len(found) > 1 else {})
        ranked = sorted(found, key=lambda e: (-self._measure(e), e.order))
        kinds = Counter(kind_name(e.kind) for e in found)
        result = {"found": len(found), "kinds": {plural(k): n for k, n in kinds.most_common()}}
        result |= self._together(found)
        rows = [self._brief(e, kind=len(kinds) > 1) for e in ranked]
        most = min(len(rows), LISTED)
        while most > 1 and len(json.dumps(_listing(result, rows, most), ensure_ascii=False)) > RESULT_MAX:
            most -= 1
        return _listing(result, rows, most)

    def one(self, e: Element) -> Fact:
        """All that is known of one element."""
        fact, net, device = self._brief(e, kind=True), self._topology, self._device(e)
        if device is None:
            node, (kv, _) = e.id, net.supply(e.id)
            fact |= {"voltage": _kv(kv), "connected": self._neighbours(node)}
            return _filled(fact | {"supply": self._supply(node)})
        section = self._editor.sections[device.section_id]
        far, near = net.far_end(section), net.near_end(section)
        record, row = net.record(device), self._row(section)
        at = row.index(device)
        ahead = [d for d in row[:at] if d.type not in _SHUNTS]
        if device.type is DeviceType.TRANSFORMER and record is not None:
            volts = [record.params.get(k) for k in ("primary_kv", "secondary_kv")]
            shown = [number(float(v)) for v in volts if isinstance(v, int | float) and v > 0]
            fact["voltage"] = f"{'/'.join(shown)} kV" if shown else None
        else:
            fact["voltage"] = _kv(net.supply(far if device.type in _SHUNTS else near)[0])
        if record is not None and not record.is_placeholder:
            fact["type"] = record.id
        fact["fed_by"] = self._called(ahead[-1]) if ahead else self._before(near)
        if device.type not in _SHUNTS:
            following = row[at + 1 :]
            fact["feeds"] = [self._called(d) for d in following[:1]] or self._after(far)
            fact["behind_it"] = self._behind(far, following)
        fact["supply"] = self._supply(near if self._open(e) else far)
        return _filled(fact)

    def feeder(self) -> Fact:
        """The feeder on screen as a whole."""
        head = self._editor.nodes.get(self.net.head_node_id)
        kinds = Counter(kind_name(e.kind) for e in self.elements if e.kind != "node")
        transformers = [e for e in self.elements if e.kind == DeviceType.TRANSFORMER.value]
        loads = [e for e in self.elements if e.kind == DeviceType.SPOT_LOAD.value]
        length = sum(d.length_m or 0.0 for d in self.net.devices if d.type.is_conductor)
        fact: Fact = {
            "feeder": self.name,
            "voltage": _kv(self.nominal_kv),
            "starts_at": head.label if head else None,
            "elements": {name if n == 1 else plural(name): n for name, n in kinds.most_common()},
            "transformers_together": _kva(transformers),
            "loads_together": _kva(loads),
            "line_length": _metres(length),
            "open": [e.name for e in self.elements if self._open(e)][:SIZES],
        }
        return _filled(fact)

    # ------------------------------------------------------------------ one element
    def _brief(self, e: Element, *, kind: bool) -> Fact:
        """An element in a list: how it is called, and how big it is."""
        device, name = self._device(e), short(e.id)
        fact: Fact = {"id": name, "name": e.label if e.label and letters(e.label) != letters(name) else None}
        if kind:
            fact["kind"] = kind_name(e.kind)
        fact["size"] = self._size(e)
        if device is not None and device.type.is_conductor:
            fact["length"] = _metres(device.length_m)
        if device is not None and device.type.is_switching:
            fact["state"] = "open" if device.is_open else "closed"
        return _filled(fact)

    def _device(self, e: Element) -> Device | None:
        return None if e.kind in ("node", "busbar") else self._editor.devices.get((DeviceType(e.kind), e.id))

    def _record(self, e: Element) -> Equipment | None:
        device = self._device(e)
        return self._topology.record(device) if device is not None else None

    def _size(self, e: Element) -> str | None:
        device = self._device(e)
        if device is None:
            return None
        if device.type.is_der:
            power, energy = (device.attributes.get(k) for k in ("kw", "kwh"))
            parts = [(power, "kW"), (energy, "kWh")] if power else [(e.rating_kva, "kVA")]
            return (
                ", ".join(f"{number(float(v))} {u}" for v, u in parts if isinstance(v, int | float) and v)
                or None
            )
        if device.type is DeviceType.SPOT_LOAD:
            return f"{number(e.rating_kva)} kVA" if e.rating_kva is not None else None
        record = self._record(e)
        return size_text(record) if record is not None and rated(record) else None

    def _measure(self, e: Element) -> float:
        """What a list is ranked by: a line's length, else the size."""
        device, record = self._device(e), self._record(e)
        if device is None:
            return 0.0
        if device.type.is_conductor:
            return device.length_m or 0.0
        power = device.attributes.get("kw") if device.type.is_der else None
        size = power if isinstance(power, int | float) else e.rating_kva
        return float(size or (rated(record) if record else None) or 0.0)

    def _together(self, found: Sequence[Element]) -> Fact:
        """What several elements come to: how many of each size, how many open and closed, and their size or length in all."""
        devices = [d for e in found if (d := self._device(e)) is not None]
        of_size = Counter(size for e in found if (size := self._size(e)) is not None)
        fact: Fact = {"of_size": dict(of_size.most_common(SIZES)) if len(of_size) > 1 else None}
        if switches := [d for d in devices if d.type.is_switching]:
            off = [e.name for e in found if self._open(e)]
            fact |= {"open": len(off), "closed": len(switches) - len(off), "open_ones": off[:SIZES]}
        if len(devices) == len(found) and all(d.type.is_conductor for d in devices):
            fact["length_together"] = _metres(sum(d.length_m or 0.0 for d in devices))
        elif {e.kind for e in found} in ({DeviceType.TRANSFORMER.value}, {DeviceType.SPOT_LOAD.value}):
            fact["together"] = _kva(found)
        return _filled(fact)

    def _open(self, e: Element) -> bool:
        device = self._device(e)
        return device is not None and device.type.is_switching and device.is_open

    # ------------------------------------------------------------------ what is before it and behind it
    def _row(self, section: Section) -> list[Device]:
        """The devices of a section in the order the power passes them."""
        starts = self._topology.near_end(section) == section.from_node
        place = {
            DeviceLocation.FROM: 0 if starts else 2,
            DeviceLocation.BODY: 1,
            DeviceLocation.TO: 2 if starts else 0,
        }
        return sorted(self._topology.on.get(section.id, ()), key=lambda d: place[d.location])

    def _called(self, d: Device) -> str:
        return f"{kind_name(d.type.value)} {d.label or short(d.id)}"

    def _bar(self, node: str) -> str | None:
        """The name of a node that has one: a busbar, or where the feeder starts."""
        return self._editor.nodes[node].label if node in self._editor.nodes else None

    def _before(self, node: str) -> str | None:
        """The last thing on the way from the source to a node."""
        while True:
            fed = self._topology.fed_by.get(node)
            if (name := self._bar(node)) or fed is None:
                return name or "the start of the feeder"
            row = [d for d in self._row(self._editor.sections[fed[0]]) if d.type not in _SHUNTS]
            if row:
                return self._called(row[-1])
            node = fed[1]

    def _after(self, node: str) -> list[str]:
        """The first things behind a node."""
        if name := self._bar(node):
            return [name]
        return self._outgoing(node)

    def _outgoing(self, node: str) -> list[str]:
        names: list[str] = []
        for s in self._topology.at.get(node, ()):
            other = s.to_node if s.from_node == node else s.from_node
            if self._topology.fed_by.get(other) != (s.id, node):
                continue
            row = self._row(s)
            names += [self._called(row[0])] if row else self._after(other)
        more = len(names) - NEIGHBOURS
        return [*names[:NEIGHBOURS], f"{more} more"] if more > 0 else names

    def _neighbours(self, node: str) -> list[str]:
        """Everything that ends at a node."""
        fed = self._topology.fed_by.get(node)
        before = [self._before(fed[1])] if fed and not self._row(self._editor.sections[fed[0]]) else []
        if fed and not before:
            before = [self._called(self._row(self._editor.sections[fed[0]])[-1])]
        return [name for name in (*before, *self._outgoing(node)) if name]

    def _behind(self, node: str, also: Sequence[Device]) -> str | None:
        """What gets its supply through an element: "2 transformers, 3 loads (420 kVA)"."""
        _, sections = self._topology.beyond(node)
        devices = [*also, *(d for s in sections for d in self._topology.on.get(s, ()))]
        transformers = sum(1 for d in devices if d.type is DeviceType.TRANSFORMER)
        loads = {d.id for d in devices if d.type is DeviceType.SPOT_LOAD}
        kva = sum(ld.kva for ld in self.net.loads if ld.device_id in loads)
        parts = [f"{n} {word if n == 1 else plural(word)}" for n, word in ((transformers, "transformer"), (len(loads), "load")) if n]  # fmt: skip
        return f"{', '.join(parts)}{f' ({number(kva)} kVA)' if loads else ''}" if parts else None

    def _supply(self, node: str) -> str | None:
        """Said only when there is none."""
        if node in self._supplied:
            return None
        for section, _ in self._topology.path(node):
            for d in self._topology.on.get(section, ()):
                if d.type.is_switching and d.is_open:
                    return f"none, {self._called(d)} is open"
        return "none"


def _listing(result: Fact, rows: Sequence[Fact], most: int) -> Fact:
    if most >= len(rows):
        return {**result, "largest_first": list(rows)}
    return {**result, "largest_first": list(rows[:most]), "smallest": rows[-1]}


def _filled(fact: Fact) -> Fact:
    return {k: v for k, v in fact.items() if v not in (None, "", [], {})}


def _kv(kv: float | None) -> str | None:
    return f"{number(kv)} kV" if kv else None


def _metres(length: float | None) -> str | None:
    return f"{number(round(length, 1))} m" if length else None


def _kva(found: Sequence[Element]) -> str | None:
    total = sum(e.rating_kva or 0.0 for e in found)
    return f"{number(round(total, 1))} kVA" if total else None


# ---------------------------------------------------------------------- in words
def told(result: Fact) -> str:
    """A result, or one element, in words by code: when no model puts it into a sentence, or puts something else into it."""
    if "id" in result:
        return _described(result)
    if "feeder" in result:
        counts = listed([f"{n} {name}" for name, n in result.get("elements", {}).items()] or ["nothing yet"])
        text = f"{result['feeder']} has {counts}"
        if length := result.get("line_length"):
            text += f", {length} of line in all"
        return f"{text}. Open: {listed(result['open'])}" if result.get("open") else text
    rows = result.get("elements") or result.get("largest_first") or []
    if not rows:
        return str(result.get("note") or result.get("problem") or "I found nothing like that on this feeder")
    if result["found"] == 1:
        return _described(rows[0])
    kinds = result.get("kinds") or Counter(plural(r["kind"]) for r in rows if "kind" in r)
    what = next(iter(kinds)) if len(kinds) == 1 else "elements"
    shown = [" ".join(filter(None, (_title(r), _amount(r), _off(r)))) for r in rows[:IN_FULL]]
    more = result["found"] - len(shown)
    return f"{result['found']} {what}: {listed(shown) if not more else ', '.join(shown)}{f' and {more} more' if more else ''}"


def all_told(results: Sequence[Fact]) -> str:
    """Several results in words, the latest ones when they are too many."""
    said = list(dict.fromkeys(told(r) for r in results))
    while len(said) > 1 and len(". ".join(said)) > TOLD_MAX:
        said.pop(0)
    return ". ".join(said)


def _title(row: Fact) -> str:
    return str(row.get("name") or row["id"])


def _amount(row: Fact) -> str | None:
    return row.get("length") or row.get("size")


def _off(row: Fact) -> str | None:
    return "(open)" if row.get("state") == "open" else None


def _described(row: Fact) -> str:
    """ "Transformer School road (TR-7), 630 kVA, 11/0.4 kV. Fed by line S2, feeds load LD-1"."""
    kind = str(row.get("kind", "element"))
    name = f"{row['name']} ({row['id']})" if row.get("name") else row["id"]
    about = [row.get(k) for k in ("size", "length", "voltage", "state")]
    text = ", ".join(str(p) for p in (f"{kind[:1].upper()}{kind[1:]} {name}", *about) if p)
    ways = [f"fed by {row['fed_by']}" if row.get("fed_by") else "", f"feeds {listed(row['feeds'])}" if row.get("feeds") else ""]  # fmt: skip
    if row.get("connected"):
        ways = [f"connected to {listed(row['connected'])}"]
    around = ", ".join(w for w in ways if w)
    text += f". {around[:1].upper()}{around[1:]}" if around else ""
    return f"{text}. Without supply" if row.get("supply") else text


def about_it(heard: str) -> bool:
    """Whether the words only ask what the selected element is: that needs no model."""
    return (
        _ABOUT_IT.fullmatch(
            re.sub(r"[?!.,]", "", heard.replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")).strip()
        )
        is not None
    )


# ---------------------------------------------------------------------- the model's sentence
def invented(answer: str, known: str) -> bool:
    """Whether an answer has a figure that is not in ``known``: neither as it is, nor in another unit (0.63 MVA for
    630 kVA), nor rounded (about 2 km for 2,040 m, level 14 for 14.2), nor worked out from two sizes the answer names as well
    ("630 and 250 kVA, so 380 kVA more")."""
    there, amounts = numbers(known), sizes(known)
    given: set[tuple[float, str | None]] = set()
    for value, unit in sizes(answer):
        near = [a for a, u in amounts if u == unit] or list(there)
        if any(_close(value, a) for a in near):
            given.add((value, unit))
    pairs = [(a, b, u) for a, u in given for b, v in given if u == v and a > b]
    if any(
        not any(u == unit and (_close(value, a - b) or _close(value, a + b)) for a, b, u in pairs)
        for value, unit in sizes(answer) - given
    ):
        return True
    exact = there | {float(round(n)) for n in there}
    rest = {n for n in numbers(SIZE.sub(" ", answer)) if n > 1 and n not in exact}
    return any(not any(_close(n, a / b) for a, b, _ in pairs) for n in rest)


def _close(value: float, to: float) -> bool:
    return abs(value - to) <= ROUNDED * to


def named(answer: str, found: Sequence[Element]) -> tuple[str, ...]:
    """The elements an answer names, in the order they were found: what "it" or "them" is about after it."""
    said = names_in(answer)
    return tuple(e.ref for e in found if {letters(short(e.id)), letters(e.label or "")} & said)
