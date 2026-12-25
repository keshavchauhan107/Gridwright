"""Intermediate representation (IR) of a hand-drawn single-line diagram.

The IR sits between recognition and the network model (docs/sld-sketch-import.md, step 1):

* **Equipment** with **terminals**, **connectivity nodes** and the **connections** between them, the way IEC CIM
  models topology (Terminal -> ConnectivityNode). Every connection carries a status (``confirmed``,
  ``proposed``, ``ambiguous``, ``rejected``), a confidence and its evidence, so an uncertain guess is never
  mistaken for verified connectivity.
* **Attributes** remember where their value came from (``read`` from the drawing, ``suggested`` by the
  system, entered by the ``user``, or ``missing``).
* **Issues** list everything a planner must look at before approval.
* **Evidence** (detections, wires, texts) and the **layout** (image positions) are kept apart from the
  topology: the IR can be validated and turned into CIM without any UI coordinates.

The module is pure (no I/O); the pipeline, the corrections and the interpreter work on copies.
"""

from __future__ import annotations

from collections import defaultdict
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

IR_VERSION = "1.0"
Point = tuple[float, float]


class BBox(BaseModel):
    """Axis-aligned box in source-image pixels (x to the right, y down)."""

    model_config = ConfigDict(frozen=True)

    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def center(self) -> Point:
        return ((self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2)

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def area(self) -> float:
        return max(0.0, self.width) * max(0.0, self.height)

    def expand(self, margin: float) -> BBox:
        return BBox(x0=self.x0 - margin, y0=self.y0 - margin, x1=self.x1 + margin, y1=self.y1 + margin)

    def contains(self, p: Point) -> bool:
        return self.x0 <= p[0] <= self.x1 and self.y0 <= p[1] <= self.y1

    def distance(self, p: Point) -> float:
        dx = max(self.x0 - p[0], 0.0, p[0] - self.x1)
        dy = max(self.y0 - p[1], 0.0, p[1] - self.y1)
        return float((dx * dx + dy * dy) ** 0.5)

    def intersection(self, other: BBox) -> float:
        ix = max(0.0, min(self.x1, other.x1) - max(self.x0, other.x0))
        iy = max(0.0, min(self.y1, other.y1) - max(self.y0, other.y0))
        return ix * iy

    def iou(self, other: BBox) -> float:
        inter = self.intersection(other)
        union = self.area + other.area - inter
        return inter / union if union > 0 else 0.0

    def union(self, other: BBox) -> BBox:
        return BBox(
            x0=min(self.x0, other.x0),
            y0=min(self.y0, other.y0),
            x1=max(self.x1, other.x1),
            y1=max(self.y1, other.y1),
        )

    def intersects(self, other: BBox) -> bool:
        return not (other.x0 > self.x1 or other.x1 < self.x0 or other.y0 > self.y1 or other.y1 < self.y0)


class AttrStatus(StrEnum):
    READ = "read"  # read from the drawing (text next to the symbol)
    SUGGESTED = "suggested"  # proposed by the system (library match, typical practice); needs acceptance
    USER = "user"  # entered or accepted by the planner
    MISSING = "missing"  # required but unknown


class Attribute(BaseModel):
    value: float | int | str | bool | None = None
    unit: str = ""
    status: AttrStatus = AttrStatus.READ
    text: str | None = Field(default=None, description="Source text on the drawing")
    reason: str | None = Field(default=None, description="Why a value was suggested")
    confidence: float = Field(default=1.0, ge=0, le=1)

    @property
    def known(self) -> bool:
        return self.value is not None and self.status is not AttrStatus.MISSING

    @property
    def settled(self) -> bool:
        """Known and not merely suggested."""
        return self.known and self.status is not AttrStatus.SUGGESTED


class ConnStatus(StrEnum):
    CONFIRMED = "confirmed"  # clear geometric contact, or confirmed by the planner
    PROPOSED = "proposed"  # likely (near miss, model says so) but not verified
    AMBIGUOUS = "ambiguous"  # several readings possible; not used in the network until resolved
    REJECTED = "rejected"  # the planner removed it

    @property
    def active(self) -> bool:
        return self in (ConnStatus.CONFIRMED, ConnStatus.PROPOSED)


class Detection(BaseModel):
    """One recognised symbol: the evidence an equipment is based on."""

    id: str
    symbol: str
    bbox: BBox
    confidence: float = Field(ge=0, le=1)
    detector: str
    label: str | None = None
    text: str | None = Field(default=None, description="Text the detector read next to the symbol")
    text_bbox: BBox | None = None


class TextItem(BaseModel):
    """Text found on the drawing (OCR or the vision model), assigned to equipment when close enough."""

    id: str
    text: str
    bbox: BBox | None = None
    confidence: float = Field(default=1.0, ge=0, le=1)
    source: str = "vlm"
    equipment_id: str | None = None


class IrTerminal(BaseModel):
    id: str
    equipment_id: str
    sequence: int = Field(ge=1)
    point: Point | None = Field(default=None, description="Where wires meet the symbol (image pixels)")


class IrEquipment(BaseModel):
    id: str
    symbol: str = Field(description="Catalogue key, or 'unknown'")
    cim_class: str | None = None
    name: str | None = None
    terminals: list[IrTerminal] = Field(default_factory=list)
    attributes: dict[str, Attribute] = Field(default_factory=dict)
    detection_ids: list[str] = Field(default_factory=list)
    bbox: BBox | None = None
    confidence: float = Field(default=1.0, ge=0, le=1)
    intended_isolated: bool = Field(
        default=False, description="Planner confirmed it is meant to be unconnected"
    )

    def attr(self, key: str) -> Any:
        a = self.attributes.get(key)
        return a.value if a is not None and a.known else None


class IrConnectivityNode(BaseModel):
    id: str
    point: Point | None = None
    junction: bool = Field(default=False, description="A drawn junction (dot or T) joins several wires here")
    label: str | None = None


class IrConnection(BaseModel):
    """Terminal -> ConnectivityNode, with how sure we are and why."""

    id: str
    terminal_id: str
    node_id: str
    status: ConnStatus = ConnStatus.CONFIRMED
    confidence: float = Field(default=1.0, ge=0, le=1)
    evidence: list[str] = Field(default_factory=list)
    source: str = Field(default="geometry", description="geometry | vlm | adjacency | user")


class IssueKind(StrEnum):
    AMBIGUOUS_CROSSING = "ambiguous_crossing"  # two lines cross, joined or not is unclear
    CROSSING = "crossing"  # two lines cross without a junction mark: treated as not connected
    AMBIGUOUS_TERMINAL = "ambiguous_terminal"  # wires reach a symbol in more places than it has terminals
    DANGLING_TERMINAL = "dangling_terminal"  # a terminal no wire reaches
    DANGLING_WIRE = "dangling_wire"  # a wire end that touches nothing
    MISSING_RATING = "missing_rating"  # required attribute missing
    UNKNOWN_SYMBOL = "unknown_symbol"
    NO_SOURCE = "no_source"
    ISLAND = "island"  # equipment not reachable from the source
    MODEL_DISAGREES = "model_disagrees"  # the vision model and the geometry disagree
    NOT_MODELLED = "not_modelled"  # recognised but outside the network model (earthing, meter)
    REVIEW_NOTE = "review_note"  # remark of the vision model's check pass


class IrIssue(BaseModel):
    id: str
    kind: IssueKind
    severity: str = Field(default="warning", pattern="^(error|warning|info)$")
    element_ids: list[str] = Field(default_factory=list)
    message: str
    resolved: bool = False
    resolution: str | None = None


class SketchSource(BaseModel):
    file_name: str = "sketch"
    media_type: str = "image/png"
    sha256: str = ""
    page: int = 1
    pages: int = 1
    width: int = 0
    height: int = 0
    preprocessing: list[str] = Field(default_factory=list)


class Wire(BaseModel):
    """A traced wire (drawing evidence and overlay); topology lives in nodes and connections."""

    id: str
    points: list[Point]
    node_id: str | None = None


class SketchMeta(BaseModel):
    feeder_name: str | None = None
    substation_code: str | None = None
    voltage_kv: float | None = None
    notes: list[str] = Field(default_factory=list)


class SketchIR(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ir_version: str = IR_VERSION
    catalogue_version: str = ""
    source: SketchSource = Field(default_factory=SketchSource)
    meta: SketchMeta = Field(default_factory=SketchMeta)
    equipment: list[IrEquipment] = Field(default_factory=list)
    nodes: list[IrConnectivityNode] = Field(default_factory=list)
    connections: list[IrConnection] = Field(default_factory=list)
    issues: list[IrIssue] = Field(default_factory=list)
    detections: list[Detection] = Field(default_factory=list)
    texts: list[TextItem] = Field(default_factory=list)
    wires: list[Wire] = Field(default_factory=list)
    recognition: dict[str, Any] = Field(default_factory=dict, description="Models, versions, timings, usage")

    # ------------------------------------------------------------------ lookups
    def equipment_by_id(self) -> dict[str, IrEquipment]:
        return {e.id: e for e in self.equipment}

    def terminals(self) -> dict[str, IrTerminal]:
        return {t.id: t for e in self.equipment for t in e.terminals}

    def node_by_id(self) -> dict[str, IrConnectivityNode]:
        return {n.id: n for n in self.nodes}

    def active_connections(self) -> list[IrConnection]:
        return [c for c in self.connections if c.status.active]

    def terminal_nodes(self) -> dict[str, IrConnection]:
        """Terminal id -> its active connection (the best one when several exist)."""
        out: dict[str, IrConnection] = {}
        rank = {ConnStatus.CONFIRMED: 0, ConnStatus.PROPOSED: 1}
        for c in self.active_connections():
            best = out.get(c.terminal_id)
            if best is None or (rank[c.status], -c.confidence) < (rank[best.status], -best.confidence):
                out[c.terminal_id] = c
        return out

    def node_members(self) -> dict[str, list[str]]:
        """Connectivity node -> terminal ids actively connected to it."""
        out: dict[str, list[str]] = defaultdict(list)
        for terminal_id, c in self.terminal_nodes().items():
            out[c.node_id].append(terminal_id)
        return out

    def open_issues(self) -> list[IrIssue]:
        return [i for i in self.issues if not i.resolved]

    def next_id(self, prefix: str) -> str:
        """A fresh id with the given prefix (E, CN, C, I, T...)."""
        used = (
            {e.id for e in self.equipment}
            | {n.id for n in self.nodes}
            | {c.id for c in self.connections}
            | {i.id for i in self.issues}
            | {d.id for d in self.detections}
            | {t.id for t in self.texts}
        )
        n = 1
        while f"{prefix}{n}" in used:
            n += 1
        return f"{prefix}{n}"

    def stats(self) -> dict[str, Any]:
        by_status: dict[str, int] = defaultdict(int)
        for c in self.connections:
            by_status[c.status.value] += 1
        return {
            "equipment": len(self.equipment),
            "nodes": len(self.nodes),
            "connections": dict(sorted(by_status.items())),
            "open_issues": len(self.open_issues()),
            "blocking_issues": sum(1 for i in self.open_issues() if i.severity == "error"),
        }
