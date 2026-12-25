"""IR + interpreted network -> single-line diagram aligned with the drawing (superimposed on it).

Positions are the processed image's pixels times :data:`~gridwright.sketch.interpret.SCHEMATIC_PER_PX`, and the
processed image is the diagram's underlay at the same scale, so every symbol, busbar and wire of the digital
SLD lies over what was drawn. See :mod:`gridwright.sld.geometry` for how symbols are turned and wires traced.
The result is the platform's SLD document (:class:`~gridwright.sld.document.DiagramFile`, source ``sketch``)
with the drawing as ``meta.gridplan.underlay``.
"""

from __future__ import annotations

from gridwright.domain.equipment import EquipmentLibrary
from gridwright.sketch.catalogue import Catalogue
from gridwright.sketch.interpret import SCHEMATIC_PER_PX, InterpretResult
from gridwright.sketch.ir import Point, SketchIR
from gridwright.sld.document import DiagramFile, SldSource, Underlay
from gridwright.sld.geometry import BusHint, ElementHint, GeometryHints, diagram_from_geometry


def _xy(p: Point) -> tuple[float, float]:
    return (round(p[0] * SCHEMATIC_PER_PX, 2), round(p[1] * SCHEMATIC_PER_PX, 2))


def sketch_underlay(ir: SketchIR, job_id: str) -> Underlay | None:
    if ir.source.width <= 0 or ir.source.height <= 0:
        return None
    return Underlay(
        href=f"/api/v1/sketches/{job_id}/files/processed",
        width=ir.source.width,
        height=ir.source.height,
        scale=SCHEMATIC_PER_PX,
        ref=f"sketch:{job_id}",
    )


def sketch_diagram(
    ir: SketchIR,
    result: InterpretResult,
    catalogue: Catalogue,
    job_id: str | None,
    library: EquipmentLibrary | None = None,
) -> DiagramFile:
    """The diagram of ``result.network`` as drawn; with a sketch job, its processed image is the underlay."""
    net = result.network
    equipment = ir.equipment_by_id()
    hints = GeometryHints()
    per_ref: dict[str, int] = {}
    for d in net.devices:
        ref = d.attributes.get("sketch_ref")
        if isinstance(ref, str):
            per_ref[ref] = per_ref.get(ref, 0) + 1
    for d in net.devices:
        ref = d.attributes.get("sketch_ref")
        eq = equipment.get(ref) if isinstance(ref, str) else None
        if d.type.is_conductor or eq is None or eq.bbox is None or per_ref.get(eq.id, 0) > 1:
            continue  # conductors are wires; equipment split into several devices (RMU ways) is laid out
        terminals = [_xy(t.point) for t in eq.terminals if t.point is not None]
        box = eq.bbox
        hints.elements[d.uid] = ElementHint(
            at=_xy(box.center), terminals=terminals,
            size=max(box.x1 - box.x0, box.y1 - box.y0) * SCHEMATIC_PER_PX,
        )  # fmt: skip

    terminal_nodes = ir.terminal_nodes()
    node_ids = {n.id for n in net.nodes}
    for eq in ir.equipment:
        sym = catalogue.get(eq.symbol)
        if sym is None or eq.bbox is None:
            continue
        if sym.platform == "source" and net.source is not None:
            hints.elements.setdefault(f"source:{net.source.id}", ElementHint(at=_xy(eq.bbox.center)))
        elif sym.platform == "bus":
            conn = next((terminal_nodes[t.id] for t in eq.terminals if t.id in terminal_nodes), None)
            node = result.node_map.get(conn.node_id) if conn else None
            if node in node_ids:
                box = eq.bbox
                w, h = (box.x1 - box.x0) * SCHEMATIC_PER_PX, (box.y1 - box.y0) * SCHEMATIC_PER_PX
                hints.buses[node] = BusHint(at=_xy(box.center), span=max(w, h), vertical=h > w)
        elif sym.platform == "rmu":
            node = f"{net.feeder_code}:{eq.id}.bus"
            if node in node_ids:
                box = eq.bbox
                w, h = (box.x1 - box.x0) * SCHEMATIC_PER_PX, (box.y1 - box.y0) * SCHEMATIC_PER_PX
                hints.buses[node] = BusHint(at=_xy(box.center), span=max(w, h), vertical=h > w)
    for node, at in result.positions.items():
        if at is not None and node in node_ids:
            hints.junctions[node] = at
    hints.polylines = [[_xy(p) for p in w.points] for w in ir.wires if len(w.points) >= 2]
    return diagram_from_geometry(
        net,
        hints,
        source=SldSource.SKETCH,
        underlay=sketch_underlay(ir, job_id) if job_id else None,
        library=library,
    )
