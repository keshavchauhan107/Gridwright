"""SLD document 2.0: the SLD editor's ``DiagramFile`` with the platform's extension fields.

Contract: ``docs/sld-document.md``. The base format is the JSON that ``ngx-sldeditor`` opens and saves
(``sld-editor/docs/data-model.md``); the platform adds ``ref`` (the network object an item draws),
``equipment`` (the device's library key) and ``meta.gridplan`` (feeder, revision, source, underlay). Every
model allows extra fields, so base-format fields this module does not name survive a round trip.

Geometry: coordinate system ``SLD-GRID`` (diagram units, y down, snap grid :data:`GRID`). A device placement
``layout[id].at`` is the symbol's *hotspot* (the local origin of the library drawing); a terminal sits at
``at + R(rot) * M(mirror) * scale * (terminal.x, terminal.y)`` with the terminal coordinates of the symbol
catalogue (``symbols.json``, a vendored copy of ``docs/nahb-schema/sld-symbols.json``).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from importlib import resources
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from gridwright.domain.enums import DeviceType
from gridwright.domain.network import Device

FORMAT = "gridplan.sld"
FORMAT_VERSION = "2.0.0"
DIAGRAM_FORMAT = "gridplan.sld/2"  # .nahb manifest.diagram_format
GRID = 10.0  # snap grid in diagram units
COORDINATE_SYSTEM_ID = "SLD-GRID"
SCALE_MIN, SCALE_MAX = 0.25, 4.0

XY = tuple[float, float]
Rot = Literal[0, 90, 180, 270]


class SldSource(StrEnum):
    """Who placed the diagram. ``auto`` diagrams are laid out again freely; the others keep their positions."""

    AUTO = "auto"  # generated from the network topology
    USER = "user"  # edited by a planner
    SKETCH = "sketch"  # read from a hand-drawn SLD (positions follow the drawing)
    VISION = "vision"  # produced by gridwright-vision
    MIGRATED = "migrated"  # converted from older positions


# --------------------------------------------------------------------------- symbol catalogue
@dataclass(frozen=True)
class SymbolSpec:
    """A symbol of the catalogue: its drawing box and pins (local coordinates, hotspot at the origin)."""

    id: str
    name: str
    category: str
    width: float
    height: float
    terminals: dict[str, XY]
    state: tuple[str, ...] = ()
    params: tuple[str, ...] = ()
    centre: XY = (0.0, 0.0)  # middle of the drawing, from the hotspot


@lru_cache(maxsize=1)
def symbol_catalogue() -> dict[str, Any]:
    """The vendored symbol catalogue (``GET /sld/symbols``)."""
    text = resources.files("gridwright.sld").joinpath("symbols.json").read_text(encoding="utf-8")
    data: dict[str, Any] = json.loads(text)
    return data


def _spec(entry: dict[str, Any]) -> SymbolSpec | None:
    try:
        box = [float(v) for v in str(entry.get("viewBox") or "").split()]
        centre = (box[0] + box[2] / 2, box[1] + box[3] / 2) if len(box) == 4 else (0.0, 0.0)
        return SymbolSpec(
            id=str(entry["id"]),
            name=str(entry.get("name") or entry["id"]),
            category=str(entry.get("category") or ""),
            width=float(entry.get("width") or 0),
            height=float(entry.get("height") or 0),
            terminals={str(t["id"]): (float(t["x"]), float(t["y"])) for t in entry.get("terminals") or []},
            state=tuple(str(s["name"]) for s in entry.get("state") or [] if "name" in s),
            params=tuple(str(p["name"]) for p in entry.get("params") or [] if "name" in p),
            centre=centre,
        )
    except (KeyError, TypeError, ValueError):
        return None


@lru_cache(maxsize=1)
def symbols() -> dict[str, SymbolSpec]:
    """Built-in symbols by kind."""
    specs = (_spec(entry) for entry in symbol_catalogue()["symbols"])
    return {s.id: s for s in specs if s is not None}


def transform(local: XY, at: XY, rot: int = 0, mirror: bool = False, scale: float = 1.0) -> XY:
    """The editor's ``transformPoint``: scale, mirror x, rotate clockwise (y down), translate."""
    x, y = local[0] * scale, local[1] * scale
    if mirror:
        x = -x
    if rot == 90:
        x, y = -y, x
    elif rot == 180:
        x, y = -x, -y
    elif rot == 270:
        x, y = y, -x
    return (x + at[0], y + at[1])


def clamp_scale(scale: float | None) -> float:
    if scale is None or scale <= 0:
        return 1.0
    return min(SCALE_MAX, max(SCALE_MIN, scale))


def snap(v: float) -> float:
    return round(v / GRID) * GRID


# --------------------------------------------------------------------------- network type <-> symbol kind
SOURCE_KIND = "grid-source"
SOURCE_PIN = "t_bottom"
# Two-pin symbols that stand for a series device: kind -> (upstream pin, downstream pin).
SERIES_PINS: dict[str, tuple[str, str]] = {
    "breaker": ("t1", "t2"),
    "load-switch": ("t1", "t2"),
    "disconnector": ("t1", "t2"),
    "fuse-switch-disconnector": ("t1", "t2"),
    "fuse": ("t1", "t2"),
    "recloser": ("t1", "t2"),
    "sectionalizer": ("t1", "t2"),
    "voltage-regulator": ("t1", "t2"),
    "transformer-2w": ("t1", "t2"),
    "autotransformer": ("t1", "t_bottom"),
}
# Symbols that hang from one node: kind -> the pin that is wired.
SHUNT_PINS: dict[str, str] = {
    "load": "t_top",
    "generator": "t_bottom",
    "shunt-capacitor": "t1",
    "pv": "t_dc",
    "battery": "t_left",
    "genset": "t_out",
}
# Rotation that turns a shunt symbol's wired pin up, towards the node it hangs from (pins drawn facing north
# need none).
SHUNT_ROT: dict[str, int] = {"generator": 180, "pv": 180, "genset": 180, "battery": 90}
KIND_TYPE: dict[str, DeviceType] = {
    "breaker": DeviceType.BREAKER,
    "load-switch": DeviceType.SWITCH,
    "disconnector": DeviceType.SWITCH,
    "fuse-switch-disconnector": DeviceType.SWITCH,
    "fuse": DeviceType.FUSE,
    "recloser": DeviceType.RECLOSER,
    "sectionalizer": DeviceType.SECTIONALIZER,
    "voltage-regulator": DeviceType.REGULATOR,
    "transformer-2w": DeviceType.TRANSFORMER,
    "autotransformer": DeviceType.TRANSFORMER,
    "shunt-capacitor": DeviceType.SHUNT_CAPACITOR,
    "load": DeviceType.SPOT_LOAD,
    "generator": DeviceType.SPOT_LOAD,  # a load with DER (attributes.der), as hand-drawn SLDs show it
    "pv": DeviceType.PV,
    "battery": DeviceType.BESS,
    "genset": DeviceType.GENERATOR,
}
_TYPE_KIND: dict[DeviceType, str] = {
    DeviceType.BREAKER: "breaker",
    DeviceType.SWITCH: "load-switch",
    DeviceType.FUSE: "fuse",
    DeviceType.RECLOSER: "recloser",
    DeviceType.SECTIONALIZER: "sectionalizer",
    DeviceType.REGULATOR: "voltage-regulator",
    DeviceType.TRANSFORMER: "transformer-2w",
    DeviceType.SHUNT_CAPACITOR: "shunt-capacitor",
    DeviceType.SPOT_LOAD: "load",
    DeviceType.PV: "pv",
    DeviceType.BESS: "battery",
    DeviceType.GENERATOR: "genset",
}
_GENERATOR_CIM = frozenset({"SynchronousMachine", "GeneratingUnit"})
# Kinds whose symbol shows the switching state, and the state key they use.
STATE_KEYS: dict[str, str] = {
    "breaker": "open",
    "load-switch": "open",
    "disconnector": "open",
    "fuse-switch-disconnector": "open",
    "recloser": "open",
    "sectionalizer": "open",
    "fuse": "blown",
}


def device_kind(device: Device) -> str | None:
    """Symbol kind of a device, or None for conductors (drawn as the wires of their section)."""
    if device.type.is_conductor:
        return None
    cim = device.attributes.get("cim_type")
    if device.type is DeviceType.SWITCH and cim == "Disconnector":
        return "disconnector"
    if device.type is DeviceType.SPOT_LOAD and (cim in _GENERATOR_CIM or device.attributes.get("der")):
        return "generator"
    return _TYPE_KIND.get(device.type)


def kind_attributes(kind: str, attributes: dict[str, Any]) -> dict[str, Any]:
    """``attributes`` of a device drawn as ``kind`` (the symbol decides ``cim_type`` / ``der``)."""
    out = dict(attributes)
    if kind == "disconnector":
        out["cim_type"] = "Disconnector"
    elif kind in ("load-switch", "fuse-switch-disconnector") and out.get("cim_type") == "Disconnector":
        out.pop("cim_type")
    elif kind == "generator":
        if out.get("cim_type") not in _GENERATOR_CIM and not out.get("der"):
            out["der"] = True
    elif kind == "load":
        if out.get("der"):
            out.pop("der")
        if out.get("cim_type") in _GENERATOR_CIM:
            out.pop("cim_type")
    return out


# --------------------------------------------------------------------------- ids and refs
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")


def safe_id(text: str) -> str:
    """A diagram id made of ``text``: letters, digits, ``_`` and ``-`` (the editor splits pins at ``.``)."""
    return _UNSAFE.sub("_", text).strip("_") or "x"


class IdAllocator:
    """Unique ids across elements, buses and junctions (numeric suffix on a clash)."""

    def __init__(self, taken: set[str] | None = None) -> None:
        self.taken: set[str] = set(taken or ())

    def take(self, wanted: str) -> str:
        candidate, n = wanted, 1
        while candidate in self.taken:
            n += 1
            candidate = f"{wanted}_{n}"
        self.taken.add(candidate)
        return candidate


def wire_id(a: str, b: str) -> str:
    """The editor's ``wireIdFromEnds``: FNV-1a over the sorted ends, base 36."""
    first, second = sorted((a, b))
    h = 0x811C9DC5
    data = f"{first}|{second}".encode("utf-16-le")
    for i in range(0, len(data), 2):  # UTF-16 code units, as charCodeAt
        h ^= data[i] | (data[i + 1] << 8)
        h = (h * 0x01000193) & 0xFFFFFFFF
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while True:
        h, r = divmod(h, 36)
        out = digits[r] + out
        if h == 0:
            return f"w_{out}"


def parse_ref(ref: str | None) -> tuple[str, str] | None:
    """``"<kind>:<id>"`` -> (kind, id); kind is a device type, ``source``, ``node`` or ``section``."""
    if not ref or ":" not in ref:
        return None
    kind, _, identifier = ref.partition(":")
    return (kind, identifier) if kind and identifier else None


def node_ref(node_id: str) -> str:
    return f"node:{node_id}"


def section_ref(section_id: str) -> str:
    return f"section:{section_id}"


def source_ref(source_id: str) -> str:
    return f"source:{source_id}"


def end_item(end: str) -> tuple[str, str | None]:
    """A wire end -> (item id, pin or None): a dotted end is a device pin, a bare one a bus or junction."""
    item, dot, pin = end.partition(".")
    return (item, pin) if dot else (end, None)


# --------------------------------------------------------------------------- models
class _Model(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)


class Underlay(_Model):
    """An image beneath the diagram: the drawing it was read from (sketch review, gridwright-vision)."""

    kind: Literal["image"] = "image"
    href: str = Field(description="URL of the image (API path for sketches)")
    width: int = Field(gt=0, description="Image width in pixels")
    height: int = Field(gt=0, description="Image height in pixels")
    at: XY = Field(default=(0.0, 0.0), description="Diagram position of the image's top-left corner")
    scale: float = Field(default=1.0, gt=0, description="Diagram units per image pixel")
    opacity: float = Field(default=0.35, ge=0, le=1)
    ref: str | None = Field(default=None, description="Origin, e.g. 'sketch:<job id>'")


class GridplanMeta(_Model):
    """The platform block ``meta.gridplan``."""

    format: Literal["gridplan.sld"] = "gridplan.sld"
    format_version: str = FORMAT_VERSION
    feeder_code: str = ""
    revision: int = Field(default=0, ge=0, description="Optimistic lock, +1 per stored change")
    source: SldSource = SldSource.AUTO
    underlay: Underlay | None = None


class DiagramMeta(_Model):
    title: str | None = None
    gridplan: GridplanMeta | None = None


class EquipmentRef(_Model):
    """Library key of a device, copied from the network on every render."""

    type: str
    id: str


class Element(_Model):
    """A device symbol. With ``ref`` it stands for a network device or the source; without, it is new
    (placed in the editor, not yet in the network) or drawing-only."""

    id: str = Field(min_length=1)
    kind: str = Field(description="Symbol id of the catalogue (or a custom kind of this document)")
    name: str | None = None
    note: str | None = None
    params: dict[str, Any] | None = None
    state: dict[str, Any] | None = None
    color: str | None = None
    label_offset: XY | None = Field(default=None, alias="labelOffset")
    label_hidden: bool | None = Field(default=None, alias="labelHidden")
    pin_labels: dict[str, str] | None = Field(default=None, alias="pinLabels")
    ref: str | None = Field(default=None, description="Network device uid '<type>:<id>' or 'source:<id>'")
    equipment: EquipmentRef | None = Field(default=None, description="Library key of the device")


class BusLayout(_Model):
    at: XY
    span: float = Field(gt=0)
    rot: Rot | None = None


class Bus(_Model):
    id: str = Field(min_length=1)
    name: str | None = None
    note: str | None = None
    params: dict[str, Any] | None = None
    layout: BusLayout | None = None
    color: str | None = None
    ref: str | None = Field(default=None, description="Network node 'node:<id>'")


class JunctionLayout(_Model):
    at: XY


class Junction(_Model):
    id: str = Field(min_length=1)
    name: str | None = None
    note: str | None = None
    params: dict[str, Any] | None = None
    layout: JunctionLayout | None = None
    ref: str | None = Field(default=None, description="Network node 'node:<id>'")


class Wire(_Model):
    id: str = Field(min_length=1)
    ends: tuple[str, str] = Field(description="Device pin '<element>.<pin>' or a bus / junction id")
    path: list[XY] | None = Field(default=None, description="Manual route, end points included")
    label: str | None = None
    color: str | None = None
    ref: str | None = Field(default=None, description="Network section 'section:<id>'")


class Placement(_Model):
    at: XY
    rot: Rot | None = None
    mirror: bool | None = None
    scale: float | None = None


class DiagramFile(_Model):
    """The single-line diagram of one feeder (``gridplan.sld`` 2.0 = the editor's ``DiagramFile``)."""

    version: Literal["1"] = "1"
    meta: DiagramMeta | None = None
    elements: list[Element] = Field(default_factory=list)
    buses: list[Bus] = Field(default_factory=list)
    junctions: list[Junction] = Field(default_factory=list)
    wires: list[Wire] = Field(default_factory=list)
    layout: dict[str, Placement] = Field(default_factory=dict)
    annotations: list[dict[str, Any]] | None = None
    sheets: list[dict[str, Any]] | None = None
    custom_kinds: list[dict[str, Any]] | None = Field(default=None, alias="customKinds")
    tags: list[dict[str, Any]] | None = None
    bindings: list[dict[str, Any]] | None = None

    # ------------------------------------------------------------------ platform block
    @property
    def gridplan(self) -> GridplanMeta:
        return self.meta.gridplan if self.meta and self.meta.gridplan else GridplanMeta()

    @property
    def feeder_code(self) -> str:
        return self.gridplan.feeder_code

    @property
    def revision(self) -> int:
        return self.gridplan.revision

    @property
    def source(self) -> SldSource:
        return self.gridplan.source

    @property
    def underlay(self) -> Underlay | None:
        return self.gridplan.underlay

    def stamp(self, **changes: Any) -> DiagramFile:
        """Set fields of ``meta.gridplan`` in place (feeder_code, revision, source, underlay); returns self."""
        meta = self.meta or DiagramMeta()
        block = (meta.gridplan or GridplanMeta()).model_copy(update=changes)
        self.meta = meta.model_copy(update={"gridplan": block})
        return self

    def dump(self) -> dict[str, Any]:
        """The JSON form (editor field names, absent instead of null)."""
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)

    def same_as(self, other: DiagramFile | None) -> bool:
        return other is not None and self.dump() == other.dump()

    def node_items(self, *, buses_first: bool = True) -> list[Bus | Junction]:
        """Busbars and junctions (the items a bare wire end names)."""
        buses: list[Bus | Junction] = list(self.buses)
        junctions: list[Bus | Junction] = list(self.junctions)
        return buses + junctions if buses_first else junctions + buses

    # ------------------------------------------------------------------ geometry
    def specs(self) -> dict[str, SymbolSpec]:
        """Symbols by kind: the catalogue plus this document's custom kinds."""
        if not self.custom_kinds:
            return symbols()
        custom = (_spec(entry) for entry in self.custom_kinds if isinstance(entry, dict))
        return {**symbols(), **{s.id: s for s in custom if s is not None}}

    def terminal_point(
        self, element: Element, pin: str, specs: dict[str, SymbolSpec] | None = None
    ) -> XY | None:
        """Diagram position of a pin, or None when the element is not placed or has no such pin."""
        spec = (specs or self.specs()).get(element.kind)
        place = self.layout.get(element.id)
        if spec is None or place is None or pin not in spec.terminals:
            return None
        return transform(
            spec.terminals[pin], place.at, place.rot or 0, bool(place.mirror), clamp_scale(place.scale)
        )

    def points(self) -> _Points:
        return _Points(self)

    def node_anchors(self) -> dict[str, XY]:
        """Network node id -> where it is drawn (its busbar, else its junction)."""
        out: dict[str, XY] = {}
        for j in self.junctions:
            ref = parse_ref(j.ref)
            if ref and ref[0] == "node" and j.layout is not None:
                out.setdefault(ref[1], j.layout.at)
        seen: set[str] = set()
        for b in self.buses:
            ref = parse_ref(b.ref)
            if ref and ref[0] == "node" and b.layout is not None and ref[1] not in seen:
                seen.add(ref[1])
                out[ref[1]] = b.layout.at
        return out

    def reference_errors(self) -> list[str]:
        """Duplicate or unusable ids, wires that end at nothing, pins a symbol does not have."""
        errors: list[str] = []
        ids = [e.id for e in self.elements] + [b.id for b in self.buses] + [j.id for j in self.junctions]
        seen: set[str] = set()
        for i in ids:
            if i in seen:
                errors.append(f"duplicate id {i!r}")
            seen.add(i)
            if "." in i:
                errors.append(f"id {i!r} contains a '.'")
        specs = self.specs()
        elements = {e.id: e for e in self.elements}
        nodes = {b.id for b in self.buses} | {j.id for j in self.junctions}
        wire_ids: set[str] = set()
        for w in self.wires:
            if w.id in wire_ids:
                errors.append(f"duplicate wire id {w.id!r}")
            wire_ids.add(w.id)
            for end in w.ends:
                item, pin = end_item(end)
                if pin is None:
                    if item not in nodes:
                        errors.append(f"wire {w.id!r} ends at unknown item {end!r}")
                elif item not in elements:
                    errors.append(f"wire {w.id!r} ends at unknown element {item!r}")
                else:
                    spec = specs.get(elements[item].kind)
                    if spec is not None and pin not in spec.terminals:
                        errors.append(f"wire {w.id!r}: {elements[item].kind} {item!r} has no pin {pin!r}")
        return errors

    def bbox(self) -> tuple[float, float, float, float] | None:
        pts: list[XY] = []
        specs = self.specs()
        for e in self.elements:
            place = self.layout.get(e.id)
            if place is None:
                continue
            spec = specs.get(e.kind)
            r = max(spec.width, spec.height) * clamp_scale(place.scale) if spec else 40.0
            pts += [(place.at[0] - r, place.at[1] - r), (place.at[0] + r, place.at[1] + r)]
        for b in self.buses:
            if b.layout is None:
                continue
            (x, y), half = b.layout.at, b.layout.span / 2
            dx, dy = (half, 0.0) if (b.layout.rot or 0) in (0, 180) else (0.0, half)
            pts += [(x - dx, y - dy), (x + dx, y + dy)]
        pts += [j.layout.at for j in self.junctions if j.layout is not None]
        pts += [p for w in self.wires for p in w.path or []]
        if not pts:
            return None
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return (min(xs), min(ys), max(xs), max(ys))


class _Points:
    """Where wire ends are drawn (indexed once per document)."""

    def __init__(self, doc: DiagramFile) -> None:
        self.doc = doc
        self.specs = doc.specs()
        self.elements = {e.id: e for e in doc.elements}
        self.buses = {b.id: b for b in doc.buses}
        self.junctions = {j.id: j for j in doc.junctions}

    def is_bus(self, end: str) -> bool:
        return end in self.buses

    def end(self, end: str, toward: XY | None = None) -> XY | None:
        """A pin, a junction, or the point of a busbar nearest ``toward`` (its centre without one)."""
        item, pin = end_item(end)
        if pin is not None:
            element = self.elements.get(item)
            return self.doc.terminal_point(element, pin, self.specs) if element else None
        bus = self.buses.get(item)
        if bus is not None:
            if bus.layout is None:
                return None
            (x, y), half = bus.layout.at, bus.layout.span / 2
            if toward is None:
                return (x, y)
            if (bus.layout.rot or 0) in (0, 180):
                return (min(max(toward[0], x - half), x + half), y)
            return (x, min(max(toward[1], y - half), y + half))
        junction = self.junctions.get(item)
        return junction.layout.at if junction is not None and junction.layout is not None else None

    def wire(self, a: str, b: str) -> tuple[XY, XY] | None:
        """End points of a wire between ``a`` and ``b`` (a busbar end faces the other end)."""
        pa = None if self.is_bus(a) else self.end(a)
        pb = self.end(b, pa) if pa is not None or not self.is_bus(b) else None
        if pa is None:
            pa = self.end(a, pb)
        if pb is None:
            pb = self.end(b, pa)
        return (pa, pb) if pa is not None and pb is not None else None

    def route(self, a: str, b: str) -> list[XY] | None:
        """An orthogonal path between two ends: straight when aligned, else one bend (leaving ``a`` vertically
        unless ``a`` is a vertical busbar)."""
        ends = self.wire(a, b)
        if ends is None:
            return None
        pa, pb = ends
        if abs(pa[0] - pb[0]) < 1e-6 or abs(pa[1] - pb[1]) < 1e-6:
            return [pa, pb]
        bus = self.buses.get(a)
        sideways = bus is not None and bus.layout is not None and (bus.layout.rot or 0) in (90, 270)
        return [pa, (pb[0], pa[1]) if sideways else (pa[0], pb[1]), pb]
