"""A made-up street for the tests: substation Riverside, feeders RVS-01 and RVS-02, with one of everything."""

from __future__ import annotations

import itertools
import math
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from rasterio.transform import from_origin

from gridwright_3d.geo import Frame
from gridwright_3d.model import SceneRequest
from gridwright_3d.scene import Scene

ORIGIN = (-50.0, -20.0)

# id: x, y (metres), length, shape, strength
POLES: dict[str, tuple[float, float, float | None, str | None, float | None]] = {
    "P1": (0, 0, 12, "circular", 600),
    "P2": (35, 0, 11, "double_t", 300),
    "P3": (70, 0, 11, "double_t", 600),
    "P4": (105, 0, 11, "circular", 600),
    "P5": (105, 35, None, None, None),  # a pole of which only the place is known
    "P6": (70, -35, 11, "circular", 300),
    "P7": (140, 35, 9, "double_t", 200),
}


def place(x: float, y: float) -> list[float]:
    lon, lat = Frame(*ORIGIN).to_lonlat(np.array(x), np.array(y))
    return [round(float(lon), 7), round(float(lat), 7)]


def _node(id: str, structure: str | None, x: float = 0.0, y: float = 0.0) -> dict[str, Any]:
    where = POLES[structure][:2] if structure in POLES else (x, y)
    return {"id": id, "lonlat": place(*where), "structure_id": structure}


def _section(id: str, a: str, b: str, **more: Any) -> dict[str, Any]:
    return {"id": id, "from_node": a, "to_node": b, "phase": "ABC"} | more


def _device(id: str, type_: str, section: str, equipment: str | None = None, **more: Any) -> dict[str, Any]:
    return {"id": id, "type": type_, "section_id": section, "equipment_id": equipment} | more


def request() -> dict[str, Any]:
    first = {
        "feeder_code": "RVS-01",
        "source": {"node_id": "N0", "kvll": 13.8},
        "nodes": [
            _node("N0", None, -60, 0), _node("N1", "P1"), _node("N2", "P2"), _node("N2b", "P2"), _node("N3", "P3"),
            _node("N4", "P4"), _node("N5", "P5"), _node("N5t", "P5"), _node("N6", "P6"), _node("N8", None, 185, 0),
        ],
        "sections": [
            _section("S1", "N0", "N1"), _section("S2", "N1", "N2"), _section("S3", "N2", "N2b"),
            _section("S4", "N3", "N2b"),  # drawn against the direction of the current
            _section("S5", "N3", "N4"), _section("S6", "N4", "N5"), _section("S7", "N5", "N5t"),
            _section("S8", "N3", "N6"), _section("S9", "N4", "N8"),
        ],
        "devices": [
            _device("B1", "breaker", "S1", location="from"),
            _device("C1", "cable", "S1", "CAB"),
            _device("L2", "overhead_line", "S2", "OHL-COVERED"),
            _device("R1", "recloser", "S3"),
            _device("L4", "overhead_line", "S4", "OHL-COVERED"),
            _device("L5", "overhead_line", "S5", "OHL-BARE"),
            _device("L6", "overhead_line", "S6", "OHL-BARE"),
            _device("F1", "fuse", "S7", location="from"),
            _device("T1", "transformer", "S7", "TR-45", location="to"),
            _device("LD1", "spot_load", "S7", location="to"),
            _device("F2", "fuse", "S8", location="from"),
            _device("L8", "overhead_line", "S8", "OHL-BARE"),
            _device("SW1", "switch", "S8", location="to", state="open"),
            _device("L9", "overhead_line", "S9", "OHL-UNKNOWN"),
        ],
    }  # fmt: skip
    second = {
        "feeder_code": "RVS-02",
        "head_node_id": "M1",
        "nodes": [_node(f"M{k}", f"P{k}") for k in (1, 2, 3, 4)],
        "sections": [_section(f"S{k}", f"M{k}", f"M{k + 1}") for k in (1, 2, 3)],
        "devices": [_device(f"L{k}", "overhead_line", f"S{k}", "OHL-COVERED") for k in (1, 2, 3)],
    }
    lv = {"feeder_code": "RVS-01", "transformer_id": "T1", "phase": "ABC"}
    grid = {
        "structures": [
            {
                "id": id, "kind": "pole", "lonlat": place(x, y), "height_m": length, "shape": shape,
                "strength_dan": strength, "material": "concrete" if shape else None,
                "attributes": {"lamps": [{"watts": 150, "type": "sodium"}]} if id in ("P5", "P7") else {},
            }
            for id, (x, y, length, shape, strength) in POLES.items()
        ] + [{"id": "U1", "kind": "underground", "lonlat": place(150, 30)}],
        "lv_segments": [
            lv | {"id": "V1", "from_node": "N5t", "to_node": "V7", "equipment_id": "LV-BUNDLED",
                  "path": [place(105, 35), place(140, 35)], "from_structure": "P5", "to_structure": "P7"},
            lv | {"id": "V2", "from_node": "V4", "to_node": "N5t", "equipment_id": "LV-BARE",
                  "path": [place(105, 0), place(105, 35)], "from_structure": "P4", "to_structure": "P5"},
            lv | {"id": "V3", "from_node": "V7", "to_node": "V8", "equipment_id": "LV-BUNDLED", "underground": True,
                  "path": [place(140, 35), place(150, 30)], "from_structure": "P7", "to_structure": "U1"},
        ],
    }  # fmt: skip
    equipment = [
        {"id": "OHL-COVERED", "type": "overhead_line",
         "params": {"geometry": "compact", "insulation": "covered", "size": "185MM2"}},
        {"id": "OHL-BARE", "type": "overhead_line", "params": {"geometry": "triangular", "size": "336.4MCM"}},
        {"id": "LV-BUNDLED", "type": "overhead_line", "params": {"geometry": "multiplex", "size": "70MM2"}},
        {"id": "LV-BARE", "type": "overhead_line", "params": {"size": "35MM2"}},
        {"id": "TR-45", "type": "transformer", "phases": 3, "rated_kva": 45},
        {"id": "CAB", "type": "cable"},
    ]  # fmt: skip
    return {"name": "Riverside", "networks": [first, second], "grid": grid, "equipment": equipment}


def draft(line: str) -> SceneRequest:
    """A feeder as a planner draws it, without structures: from the substation along the street to a ring main unit at
    250 m, where a branch of 30 m leads to a transformer, and on to 500 m. ``line``: overhead_line or cable."""
    places = {"N0": (0, 0), "N1": (250, 0), "N2": (252, 0), "N3": (254, 0), "N4": (500, 0), "N5": (250, 30),
              "N6": (250, 38)}  # fmt: skip
    ends = {"S1": "N0 N1", "S2": "N1 N2", "S3": "N2 N3", "S4": "N3 N4", "S5": "N1 N5", "S6": "N5 N6"}
    conductors = {"S1": line, "S2": "overhead_line", "S3": "overhead_line", "S4": line, "S5": line}
    network = {
        "feeder_code": "RVS-01",
        "source": {"node_id": "N0", "kvll": 13.8},
        "nodes": [{"id": n, "lonlat": place(*xy)} for n, xy in places.items()],
        "sections": [{"id": s, "from_node": n[:2], "to_node": n[3:]} for s, n in ends.items()],
        "devices": [
            *({"id": f"L{s}", "type": kind, "section_id": s} for s, kind in conductors.items()),
            {"id": "B1", "type": "breaker", "section_id": "S1", "location": "from"},
            {"id": "SW1", "type": "switch", "section_id": "S2", "location": "from"},
            {"id": "SW2", "type": "switch", "section_id": "S3", "location": "to"},
            {"id": "F1", "type": "fuse", "section_id": "S5", "location": "from"},
            {"id": "T1", "type": "transformer", "section_id": "S5", "location": "to"},
            {"id": "LD1", "type": "spot_load", "section_id": "S6"},
        ],
    }
    return scene_request(networks=[network], grid={})


# id: x, y (metres), length, kind, shape, strength: they carry the lines H1 and H2 of 138 kV
TOWERS: dict[str, tuple[float, float, float, str, str, float | None]] = {
    "T1": (-150, 60, 28, "tower", "self_supporting", 5700),
    "T2": (30, 60, 28, "tower", "self_supporting", None),
    "T3": (210, 60, 26, "pole", "circular", 2000),
    "T4": (390, 60, 24, "tower", "double_t", None),
    "T5": (120, 220, 25, "tower", "rectangular", 5700),
}


def high_voltage(kv: float = 138.0) -> dict[str, Any]:
    """A grid with two lines that share their towers as far as T2: H1 goes straight on to T4, H2 turns to T5."""
    lines = {"H1": ("Riverside - North", ["T1", "T2", "T3", "T4"]), "H2": ("Riverside - West", ["T1", "T2", "T5"])}
    return {
        "structures": [
            {"id": id, "kind": kind, "lonlat": place(x, y), "height_m": length, "shape": shape,
             "strength_dan": strength, "material": "concrete"}
            for id, (x, y, length, kind, shape, strength) in TOWERS.items()
        ],
        "hv_lines": [{"id": id, "name": name, "nominal_kv": kv} for id, (name, _) in lines.items()],
        "hv_segments": [
            {"id": f"{line}-{k}", "line_id": line, "phase": "ABC", "equipment_id": "OHL-HV",
             "from_node": f"{line}:{a}", "to_node": f"{line}:{b}", "from_structure": a, "to_structure": b,
             "path": [place(*TOWERS[a][:2]), place(*TOWERS[b][:2])]}
            for line, (_, way) in lines.items() for k, (a, b) in enumerate(itertools.pairwise(way), 1)
        ],
    }  # fmt: skip


# A yard south-east of the street. Its bays run along u, 20 degrees north of east; v is to the left of that.
YARD, TURN = (400.0, -300.0), math.radians(20)
# id: u, v (metres), kind, voltage, nodes on both sides
YARD_DEVICES: dict[str, tuple[float, float, str, float, str, str]] = {
    "D1": (-64.0, -11, "disconnector", 138, "BUS", "n1"),
    "K1": (-59.0, -11, "breaker", 138, "n1", "n2"),
    "D2": (-54.5, -11, "disconnector", 138, "n2", "P1"),
    "D3": (-64.0, 0, "disconnector", 138, "BUS", "n3"),
    "K2": (-59.0, 0, "breaker", 138, "n3", "n4"),
    "D4": (-54.5, 0, "disconnector", 138, "n4", "P2"),
    "D5": (-64.0, 11, "disconnector", 138, "n5", "BUS"),
    "K3": (-59.0, 11, "breaker", 138, "n6", "n5"),
    "D6": (-54.5, 11, "disconnector", 138, "L1", "n6"),  # the bay of a line: nothing is joined to L1
    "K4": (22.0, 0, "breaker", 69, "S2", "m1"),
    "D7": (27.0, 0, "disconnector", 69, "m1", "m2"),
    "K5": (18.0, -20, "breaker", 13.8, "S1", "g1"),
    "K6": (18.0, -20, "breaker", 13.8, "g1", "g2"),  # at the same place: two cubicles
    "Q1": (5.0, -28, "capacitor_bank", 13.8, "g2", ""),
}
OFFICE = (-95.0, -30.0)  # the place that stands for the whole substation


def in_yard(u: float, v: float) -> tuple[float, float]:
    c, s = math.cos(TURN), math.sin(TURN)
    return YARD[0] + u * c - v * s, YARD[1] + u * s + v * c


def substation() -> dict[str, Any]:
    """Three bays of 138 kV at one busbar: two lead to transformers, the third to the line H9 that ends near it."""

    def device(id: str, kind: str, at: tuple[float, float], kv: float | None, *nodes: str) -> dict[str, Any]:
        a, b = (n or None for n in (*nodes, "", "")[:2])
        return {"id": id, "substation_code": "RVS", "kind": kind, "name": f"RVS {id}", "nominal_kv": kv,
                "lonlat": place(*in_yard(*at)), "from_node": a, "to_node": b}  # fmt: skip

    def transformer(id: str, v: float, low: float, *nodes: str) -> dict[str, Any]:
        return {"id": id, "substation_code": "RVS", "name": f"RVS {id}", "lonlat": place(*in_yard(0.0, v)),
                "primary_kv": 138, "secondary_kv": low, "rated_mva": 20, "forced_mva": [26, 32],
                "primary_node": nodes[0], "secondary_node": nodes[1]}  # fmt: skip

    towers = {"E1": (-86.0, 14.0), "E2": (-240.0, 60.0), "E3": (-48.0, 32.0), "E4": (-48.0, 200.0)}
    lines = {"H9": (138.0, "E1", "E2"), "H8": (69.0, "E3", "E4")}  # H8 ends closer to the bay, but has another voltage
    return {
        "power_transformers": [transformer("T1", -11, 13.8, "P1", "S1"), transformer("T2", 0, 69, "P2", "S2")],
        "substation_equipment": [
            *(device(id, kind, (u, v), kv, *nodes) for id, (u, v, kind, kv, *nodes) in YARD_DEVICES.items()),
            device("B1", "busbar", OFFICE, 138, "BUS"), device("BAY", "bay", OFFICE, None),
            *(device(id, "disconnector", OFFICE, 13.8, f"{id}a", f"{id}b") for id in ("X1", "X2")),
        ],
        "structures": [
            {"id": id, "kind": "tower", "lonlat": place(*in_yard(*at)), "height_m": 28, "shape": "double_t"}
            for id, at in towers.items()
        ],
        "hv_lines": [{"id": id, "name": id, "nominal_kv": kv} for id, (kv, _, _) in lines.items()],
        "hv_segments": [
            {"id": f"{id}-1", "line_id": id, "from_node": f"{id}:{b}", "to_node": f"{id}:{a}", "from_structure": b,
             "to_structure": a, "path": [place(*in_yard(*towers[b])), place(*in_yard(*towers[a]))]}
            for id, (_, a, b) in lines.items()
        ],
    }  # fmt: skip


def scene_request(**change: Any) -> SceneRequest:
    return SceneRequest.model_validate(request() | change)


def high_voltage_request(kv: float = 138.0, **change: Any) -> SceneRequest:
    """The first feeder of the street with the lines that pass it."""
    street = request()
    grid = high_voltage(kv) | change
    grid["structures"] = [*street["grid"]["structures"], *grid["structures"]]
    line = {"id": "OHL-HV", "type": "overhead_line", "params": {"size": "477MCM"}}
    return scene_request(networks=street["networks"][:1], grid=grid, equipment=[*street["equipment"], line])


def substation_request(**change: Any) -> SceneRequest:
    """The first feeder of the street and the substation."""
    street = request()
    grid = substation() | change
    grid["structures"] = [*street["grid"]["structures"], *grid["structures"]]
    return scene_request(networks=street["networks"][:1], grid=grid)


def hill(lon: Any, lat: Any) -> Any:
    """Height of the made-up ground: a slope with bumps of the size a 30 m elevation model shows."""
    x, y = Frame(*ORIGIN).to_local(np.asarray(lon), np.asarray(lat))
    return 1000.0 + 0.04 * x - 0.02 * y + 5.0 * np.sin(x / 150.0) * np.cos(y / 120.0)


def write_elevation(folder: Path, name: str = "ground.tif", *, west: float | None = None, size: int = 240) -> Path:
    """An elevation model of 1 arc second around the street, like the tiles of Copernicus GLO-30."""
    step = 1 / 3600
    left = (ORIGIN[0] - size / 2 * step) if west is None else west
    top = ORIGIN[1] + size / 2 * step
    lon = left + (np.arange(size) + 0.5) * step
    lat = top - (np.arange(size) + 0.5) * step
    heights = hill(*np.meshgrid(lon, lat)).astype(np.float32)
    path = folder / name
    profile = {"driver": "GTiff", "width": size, "height": size, "count": 1, "dtype": "float32", "crs": "EPSG:4326"}
    with rasterio.open(path, "w", **profile, transform=from_origin(left, top, step, step)) as out:
        out.write(heights, 1)
    return path


def in_scene(scene: Scene, x: float, y: float) -> tuple[float, float]:
    """Where a point of the street lies in the frame of a scene."""
    lon, lat = place(x, y)
    (sx,), (sy,) = Frame(scene.lon, scene.lat).to_local(np.array([lon]), np.array([lat]))
    return float(sx), float(sy)


def metres(a: tuple[float, float], b: tuple[float, float]) -> float:
    (x,), (y,) = Frame(*a).to_local(np.array([b[0]]), np.array([b[1]]))
    return math.hypot(float(x), float(y))
