"""Convert a feeder network to GeoJSON for map rendering (MapLibre) and external GIS tools.

Two views share one renderer:

* ``geo``: real WGS84 coordinates.
* ``schematic``: the node positions of the feeder's single-line diagram (:mod:`gridplan.sld`, diagram
  units) mapped to small pseudo-degrees around (0, 0). Only previews use it (the chat approval card); the
  application draws the SLD itself from the SLD document (``GET /feeders/{code}/sld``).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from enum import StrEnum
from typing import Any

from gridwright.domain.enums import DeviceLocation, DeviceType, NetworkMode
from gridwright.domain.grid import GridModel
from gridwright.domain.hierarchy import Feeder, Substation
from gridwright.domain.network import Device, FeederNetwork
from gridwright.sld.document import DiagramFile
from gridwright.sld.layout import auto_layout

SCHEMATIC_SCALE = 0.00002  # degrees per diagram unit

# Rendering priority when a section carries several devices: the most significant wins the "kind".
_KIND_PRIORITY = [
    DeviceType.BREAKER,
    DeviceType.TRANSFORMER,
    DeviceType.SWITCH,
    DeviceType.FUSE,
    DeviceType.RECLOSER,
    DeviceType.SECTIONALIZER,
    DeviceType.SPOT_LOAD,
    DeviceType.PV,
    DeviceType.BESS,
    DeviceType.GENERATOR,
    DeviceType.CABLE,
    DeviceType.OVERHEAD_LINE,
]


class View(StrEnum):
    GEO = "geo"
    SCHEMATIC = "schematic"


def _kind(devices: list[Device]) -> str:
    types = {d.type for d in devices}
    return next((t.value for t in _KIND_PRIORITY if t in types), "section")


def schematic_lonlat(xy: tuple[float, float]) -> tuple[float, float]:
    return (round(xy[0] * SCHEMATIC_SCALE, 7), round(-xy[1] * SCHEMATIC_SCALE, 7))


def node_coordinates(
    net: FeederNetwork, view: View, diagram: DiagramFile | None = None
) -> dict[str, tuple[float, float]]:
    if view is View.GEO:
        return {n.id: n.lonlat for n in net.nodes if n.lonlat}
    sld = diagram or auto_layout(net)
    return {node: schematic_lonlat(at) for node, at in sld.node_anchors().items()}


def feeder_to_geojson(
    net: FeederNetwork,
    view: View = View.GEO,
    *,
    include_nodes: bool = True,
    diagram: DiagramFile | None = None,
) -> dict[str, Any]:
    """FeatureCollection: sections (LineString), devices and nodes (Point), and the source."""
    coords = node_coordinates(net, view, diagram)
    by_section: dict[str, list[Device]] = defaultdict(list)
    for d in net.devices:
        by_section[d.section_id].append(d)
    labels = {n.id: n.label for n in net.nodes}

    features: list[dict[str, Any]] = []
    for s in net.sections:
        start, end = coords.get(s.from_node), coords.get(s.to_node)
        if not (start and end):
            continue
        devices = by_section.get(s.id, [])
        conductor = next((d for d in devices if d.type.is_conductor), None)
        vertices = [list(v) for v in s.vertices] if view is View.GEO else []
        features.append(
            {
                "type": "Feature",
                "id": f"section:{s.id}",
                "geometry": {"type": "LineString", "coordinates": [list(start), *vertices, list(end)]},
                "properties": {
                    "layer": "section",
                    "feeder": net.feeder_code,
                    "id": s.id,
                    "phase": s.phase.value,
                    "phases": s.phase.size,
                    "kind": _kind(devices),
                    "conductor": conductor.type.value if conductor else None,
                    "equipment_id": conductor.equipment_id if conductor else None,
                    "length_m": conductor.length_m if conductor else None,
                    "devices": [d.uid for d in devices],
                    "open": any(d.type.is_switching and d.is_open for d in devices),
                },
            }
        )
        for d in devices:
            if d.type.is_conductor:
                continue
            point = end if d.location is DeviceLocation.TO else start
            if d.location is DeviceLocation.BODY:
                point = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
            features.append(
                {
                    "type": "Feature",
                    "id": d.uid,
                    "geometry": {"type": "Point", "coordinates": list(point)},
                    "properties": {
                        "layer": "device",
                        "feeder": net.feeder_code,
                        "type": d.type.value,
                        "id": d.id,
                        "section_id": s.id,
                        "equipment_id": d.equipment_id,
                        "state": d.state.value,
                        "label": d.label,
                        "phase": (d.phase or s.phase).value,
                        **({"kw": d.attributes.get("kw")} if d.type.is_der else {}),
                    },
                }
            )
    if include_nodes:
        for node_id, point in coords.items():
            features.append(
                {
                    "type": "Feature",
                    "id": f"node:{node_id}",
                    "geometry": {"type": "Point", "coordinates": list(point)},
                    "properties": {
                        "layer": "node",
                        "feeder": net.feeder_code,
                        "id": node_id,
                        "label": labels.get(node_id),
                        "head": node_id == net.head_node_id,
                    },
                }
            )
    if net.source and coords.get(net.source.node_id):
        features.append(
            {
                "type": "Feature",
                "id": f"source:{net.source.id}",
                "geometry": {"type": "Point", "coordinates": list(coords[net.source.node_id])},
                "properties": {
                    "layer": "source",
                    "feeder": net.feeder_code,
                    "id": net.source.id,
                    "equipment_id": net.source.equipment_id,
                    "kvll": net.source.kvll,
                    "label": labels.get(net.source.node_id),
                },
            }
        )
    xs = [p[0] for p in coords.values()]
    ys = [p[1] for p in coords.values()]
    bbox = [min(xs), min(ys), max(xs), max(ys)] if xs else None
    return {
        "type": "FeatureCollection",
        "features": features,
        "bbox": bbox,
        "properties": {"feeder": net.feeder_code, "view": view.value, **net.summary()},
    }


def overview_features(net: FeederNetwork) -> list[dict[str, Any]]:
    """One feeder's sections and sources for the overview, with only the properties the map layer uses."""
    features: list[dict[str, Any]] = []
    for feature in feeder_to_geojson(net, View.GEO, include_nodes=False)["features"]:
        props = feature["properties"]
        if props["layer"] == "section":
            feature["properties"] = {
                "layer": "section",
                "feeder": net.feeder_code,
                "id": props["id"],
                "phase": props["phase"],
                "open": props["open"],
            }
            features.append(feature)
        elif props["layer"] == "source":
            features.append(feature)
    return features


def overview_collection(
    feeders: Iterable[Feeder],
    networks: Mapping[str, FeederNetwork],
    built: Callable[[FeederNetwork], list[dict[str, Any]]] = overview_features,
) -> dict[str, Any]:
    """Sections and sources of every georeferenced feeder in one collection (map context layer).

    Reference implementation for in-memory stores; ``gridwright.db.repository.load_overview`` builds the
    same collection with set-based SQL. ``built`` gives one feeder's features (the in-memory store keeps them).
    """
    feeders = list(feeders)
    features: list[dict[str, Any]] = []
    for f in feeders:
        net = networks.get(f.code)
        if f.mode is not NetworkMode.SCHEMATIC and net is not None:
            features += built(net)
    return {
        "type": "FeatureCollection",
        "features": features,
        "bbox": None,
        "properties": {"feeders": len(feeders)},
    }


def grid_collection(grid: GridModel, substations: list[Substation]) -> dict[str, Any]:
    """HV lines, power transformers and substations as one GeoJSON collection."""
    lines = {ln.id: ln for ln in grid.hv_lines}
    features: list[dict[str, Any]] = [
        {
            "type": "Feature",
            "id": f"hv_segment:{s.id}",
            "geometry": {"type": "LineString", "coordinates": [list(p) for p in s.path]},
            "properties": {
                "layer": "hv_line",
                "id": s.line_id,
                "name": lines[s.line_id].name,
                "kv": lines[s.line_id].nominal_kv,
                "underground": s.underground,
            },
        }
        for s in grid.hv_segments
        if s.line_id in lines
    ]
    features += [
        {
            "type": "Feature",
            "id": f"power_transformer:{t.id}",
            "geometry": {"type": "Point", "coordinates": list(t.lonlat)},
            "properties": {
                "layer": "power_transformer",
                "id": t.id,
                "substation": t.substation_code,
                "mva": t.rated_mva,
                "ratio": f"{t.primary_kv:g}/{t.secondary_kv:g} kV",
            },
        }
        for t in grid.power_transformers
        if t.lonlat
    ]
    features += [
        {
            "type": "Feature",
            "id": f"substation:{s.code}",
            "geometry": {"type": "Point", "coordinates": list(s.location)},
            "properties": {
                "layer": "substation",
                "id": s.code,
                "name": s.name,
                "kv": s.voltage_primary_kv,
                "mva": s.capacity_mva,
            },
        }
        for s in substations
        if s.location
    ]
    return {"type": "FeatureCollection", "features": features}
