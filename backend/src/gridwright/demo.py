"""A made-up network where the demonstration capture of gridwright-3d was photographed (gridwright-3d/docs/captures.md).

Its two pad-mounted transformers and the street lamp stand where the photographs show real ones; their places were
measured in the original photos, without the capture. Everything else is invented: names, ratings, cables, and the
overhead line, which is a plan across a lawn.
"""

from __future__ import annotations

import itertools
import math
from typing import Any

from gridwright.domain.enums import DeviceLocation, DeviceType, EquipmentType
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.geometry import LonLat
from gridwright.domain.grid import GridModel, LvSegment, Structure
from gridwright.domain.hierarchy import Feeder, Hierarchy, Region, SubRegion, Substation
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section, Source
from gridwright.formats.nahb import NahbDocument

ORIGIN = (-93.4158, 45.0352)
FEEDER = "MDW-01"
KV = 12.47

# metres east and north of the origin
MEASURED = {"T1": (54.975, 78.021), "T2": (19.892, -10.842), "LAMP-1": (27.505, 89.915)}
HEAD = (64.0, 112.0)
POLES = {"P-1": (45.0, 28.0), "P-2": (47.5, -4.0), "P-3": (50.0, -36.0), "P-4": (52.5, -66.0)}


def place(east: float, north: float) -> LonLat:
    lat = math.radians(ORIGIN[1])
    e2, a = 0.00669437999014, 6378137.0  # WGS84
    w = math.sqrt(1 - e2 * math.sin(lat) ** 2)
    ky, kx = a * (1 - e2) / w**3, a / w * math.cos(lat)
    return round(ORIGIN[0] + math.degrees(east / kx), 7), round(ORIGIN[1] + math.degrees(north / ky), 7)


def _transformer(section: str, name: str) -> list[Device]:
    end: dict[str, Any] = {"section_id": section, "location": DeviceLocation.TO}
    return [
        Device(id=name, type=DeviceType.TRANSFORMER, equipment_id="PAD-100", **end),
        Device(id=f"LD-{name}", type=DeviceType.SPOT_LOAD, **end),
    ]


def demo_document() -> NahbDocument:
    nodes = [
        Node(id="N0", lonlat=place(*HEAD)),
        *(Node(id=t, lonlat=place(*MEASURED[t])) for t in ("T1", "T2")),
    ]
    nodes += [Node(id=p, lonlat=place(*xy), structure_id=p) for p, xy in POLES.items()]
    where = {"N0": HEAD, **MEASURED, **POLES}
    spans = [
        ("S1", "N0", "T1", DeviceType.CABLE, []),
        ("S2", "T1", "P-1", DeviceType.CABLE, [(53.5, 50.0)]),
        ("S3", "P-1", "P-2", DeviceType.OVERHEAD_LINE, []),
        ("S4", "P-2", "P-3", DeviceType.OVERHEAD_LINE, []),
        ("S5", "P-3", "P-4", DeviceType.OVERHEAD_LINE, []),
        ("S6", "P-2", "T2", DeviceType.CABLE, []),
    ]
    sections, devices = [], []
    for id_, a, b, kind, bends in spans:
        path = [where[a], *bends, where[b]]
        length = round(sum(math.dist(p, q) for p, q in itertools.pairwise(path)), 1)
        sections.append(Section(id=id_, from_node=a, to_node=b, vertices=[place(*p) for p in bends]))
        equipment = "CABLE-50" if kind is DeviceType.CABLE else "LINE-70"
        devices.append(
            Device(id=f"C-{id_}", type=kind, section_id=id_, equipment_id=equipment, length_m=length)
        )
    devices += [*_transformer("S1", "T1"), *_transformer("S6", "T2")]
    network = FeederNetwork(
        feeder_code=FEEDER,
        head_node_id="N0",
        source=Source(id="SRC", node_id="N0", kvll=KV, frequency_hz=60),
        nodes=nodes,
        sections=sections,
        devices=devices,
        loads=[CustomerLoad(device_id=f"LD-{t}", customer_id=f"HOUSES-{t}", kva=60) for t in ("T1", "T2")],
    )
    pole: dict[str, Any] = {"kind": "pole", "shape": "circular"}
    structures = [
        Structure(id=p, lonlat=place(*xy), height_m=12, material="wood", strength_dan=600, **pole)
        for p, xy in POLES.items()
    ]
    lamp = {"lamps": [{"watts": 50, "type": "led"}]}
    structures.append(
        Structure(
            id="LAMP-1",
            lonlat=place(*MEASURED["LAMP-1"]),
            height_m=5,
            material="steel",
            attributes=lamp,
            **pole,
        )
    )
    path = [where["T1"], where["LAMP-1"]]
    to_lamp = LvSegment(
        id="L1",
        feeder_code=FEEDER,
        transformer_id="T1",
        equipment_id="CABLE-LV",
        length_m=round(math.dist(*path), 1),
        path=[place(*p) for p in path],
        underground=True,
        from_node="T1",
        to_node="LAMP-1",
        to_structure="LAMP-1",
    )
    return NahbDocument(
        title="Demonstration beside the capture of gridwright-3d (made up)",
        hierarchy=Hierarchy(
            regions=[Region(code="DEMO", name="Demonstration")],
            sub_regions=[SubRegion(code="DEMO-LAKES", name="Lakes", region_code="DEMO")],
            substations=[
                Substation(code="MDW", name="Meadow", sub_region_code="DEMO-LAKES", voltage_secondary_kv=KV)
            ],
            feeders=[Feeder(code=FEEDER, name="Meadow 1", substation_code="MDW", voltage_kv=KV)],
        ),
        networks=[network],
        equipment=EquipmentLibrary(items=_equipment()),
        grid=GridModel(structures=structures, lv_segments=[to_lamp]),
        provenance={"source": "demo"},
    )


def _equipment() -> list[Equipment]:
    line = {"geometry": "triangular", "size": "70MM2", "r1_ohm_per_km": 0.44, "x1_ohm_per_km": 0.36}
    cable = {"r1_ohm_per_km": 0.64, "x1_ohm_per_km": 0.14, "r0_ohm_per_km": 1.9, "x0_ohm_per_km": 0.35}
    line |= {"r0_ohm_per_km": 0.62, "x0_ohm_per_km": 1.6}
    rated: dict[str, Any] = {"rated_kv": KV, "phases": 3, "source": "demo"}
    return [
        Equipment(type=EquipmentType.OVERHEAD_LINE, id="LINE-70", rated_current_a=230, params=line, **rated),
        Equipment(type=EquipmentType.CABLE, id="CABLE-50", rated_current_a=170, params=cable, **rated),
        Equipment(
            type=EquipmentType.CABLE,
            id="CABLE-LV",
            rated_current_a=95,
            params={
                "r1_ohm_per_km": 1.91,
                "x1_ohm_per_km": 0.08,
                "r0_ohm_per_km": 7.6,
                "x0_ohm_per_km": 0.32,
            },
            **(rated | {"rated_kv": 0.208}),
        ),
        Equipment(type=EquipmentType.TRANSFORMER, id="PAD-100", rated_kva=100, **rated),
    ]
