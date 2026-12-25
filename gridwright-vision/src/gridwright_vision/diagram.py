"""The diagram: what was read from the drawing, before it becomes a FeederNetwork.

Both recognition modes (hybrid CV + vision model, and vision-only) produce a ``Diagram``; ``build.py`` turns it
into network.schema.json. Coordinates are pixels of the prepared image.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

Box = tuple[int, int, int, int]  # x0, y0, x1, y1
Point = tuple[float, float]


def box_center(b: Box) -> Point:
    return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)


@dataclass
class Component:
    id: str
    cls: str  # catalogue class name
    box: Box | None = None
    name: str | None = None  # designation written next to it (e.g. "VCB-3", "DT 12")
    text: str = ""  # all text attached to it, raw
    ratings: dict[str, Any] = field(default_factory=dict)  # parsed: kva, kv, kv_ratio, current_a, length_m, ...
    normally_open: bool = False
    terminals: list[str | None] = field(default_factory=list)  # net id per terminal (None = open end)
    confidence: float = 1.0
    evidence: str = "cv+vlm"  # cv+vlm | vlm | critic
    marks: list[str] = field(default_factory=list)  # Set-of-Mark ids it came from
    terminal_points: list[Point | None] = field(default_factory=list)  # where the wires reach each terminal
    pieces: list[str | None] = field(default_factory=list)  # per terminal: the piece of its net it is drawn on


@dataclass
class Net:
    """One electrical node: everything joined by drawn wire (a busbar is one net)."""

    id: str
    point: Point | None = None
    label: str | None = None
    is_busbar: bool = False
    kv: float | None = None
    confidence: float = 1.0
    extent: Box | None = None  # drawn extent of a busbar line
    # A current transformer drawn in the line joins both sides into one net; the drawing still has two pieces of
    # wire there. Piece ids, the main one (the busbar, else the busiest) first; empty when the net is one piece.
    pieces: list[str] = field(default_factory=list)


@dataclass
class Issue:
    kind: str  # ambiguous_crossing | dangling | unknown_symbol | missed_symbol | vlm_disagrees | ...
    message: str
    refs: list[str] = field(default_factory=list)
    severity: str = "warning"  # info | warning | error


@dataclass
class Diagram:
    width: int
    height: int
    components: list[Component] = field(default_factory=list)
    nets: list[Net] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    title: str | None = None
    voltages_kv: list[float] = field(default_factory=list)
    mode: str = "hybrid"
    wires: list[list[Point]] = field(default_factory=list)  # traced wire paths, for the SLD's wire routes
    wire_pieces: list[str | None] = field(default_factory=list)  # per traced path: the net piece it belongs to
    # recognised symbols the network has no device for (CT, PT, arrester, earth, meter, relay): drawn in the SLD
    extras: list[Component] = field(default_factory=list)

    def net(self, net_id: str) -> Net | None:
        return next((n for n in self.nets if n.id == net_id), None)

    def component(self, comp_id: str) -> Component | None:
        return next((c for c in self.components if c.id == comp_id), None)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Diagram:
        """The diagram stored in a report (``report["diagram"]``), for evaluation after the fact."""
        d = dict(data)
        comps = [Component(**c) for c in d.pop("components", [])]
        extras = [Component(**c) for c in d.pop("extras", [])]
        nets = [Net(**n) for n in d.pop("nets", [])]
        issues = [Issue(**i) for i in d.pop("issues", [])]
        return cls(components=comps, extras=extras, nets=nets, issues=issues, **d)
