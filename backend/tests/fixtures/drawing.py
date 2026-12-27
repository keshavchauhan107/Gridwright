"""A small equipment library and three 11 kV feeders for the voice tests: one to extend, one still empty, and a larger one to
ask about.

N0 (RIVERSIDE) --S1: BRK-1, line-- N1 --S2: FU-9, line, TR-7 "School road"-- N2 --S4: LD-1-- N4
                                   N1 --S3: line-- N3

The larger one goes on from N3: S5 (SW-1, TR-8 "Market"), S7 (SW-2, open, TR-10) and S9 (TR-9 with a load and a PV system).
"""

from __future__ import annotations

from typing import Any

from gridwright.domain.enums import DeviceLocation, DeviceType, EquipmentType, SwitchState
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section, Source

E = EquipmentType


def _eq(etype: EquipmentType, name: str, **fields: Any) -> Equipment:
    return Equipment(type=etype, id=name, **fields)


def _dt(name: str, kva: float, high: float = 11.0, low: float = 0.4, phases: int = 3) -> Equipment:
    params = {"primary_kv": high, "secondary_kv": low}
    return _eq(E.TRANSFORMER, name, rated_kva=kva, rated_kv=high, phases=phases, params=params)


def library() -> EquipmentLibrary:
    return EquipmentLibrary(
        items=[
            _dt("3P_11/0.4KV_75KVA", 75),
            _dt("3P_11/0.4KV_100KVA", 100),
            _dt("3P_11/0.4KV_250KVA", 250),
            _dt("3P_11/0.4KV_630KVA", 630),
            _dt("1P_6.35/0.24KV_25KVA", 25, 6.35, 0.24, 1),
            _eq(E.OVERHEAD_LINE, "11KV_3P_AL_50MM2_BARE", rated_kv=11, phases=3, rated_current_a=150),
            _eq(E.OVERHEAD_LINE, "11KV_3P_AL_120MM2_BARE", rated_kv=11, phases=3, rated_current_a=300),
            _eq(E.OVERHEAD_LINE, "11KV_1P_AL_50MM2_BARE", rated_kv=11, phases=1, rated_current_a=150),
            _eq(E.OVERHEAD_LINE, "0.4KV_3P_AL_50MM2", rated_kv=0.4, phases=3, rated_current_a=140),
            _eq(E.OVERHEAD_LINE, "0.4KV_3P_AL_95MM2", rated_kv=0.4, phases=3, rated_current_a=220),
            _eq(E.CABLE, "11KV_3P_CU_95MM2_XLPE", rated_kv=11, phases=3, rated_current_a=280),
            _eq(E.BREAKER, "11KV_BREAKER_630A", rated_kv=11, rated_current_a=630),
            _eq(E.SWITCH, "11KV_KNIFE_SWITCH_400A", rated_kv=11, rated_current_a=400),
            _eq(E.SWITCH, "11KV_LOAD_BREAK_SWITCH_630A", rated_kv=11, rated_current_a=630),
            _eq(E.FUSE, "11KV_FUSE_5H", rated_kv=11, rated_current_a=5),
            _eq(E.FUSE, "11KV_FUSE_10K", rated_kv=11, rated_current_a=10),
            _eq(E.FUSE, "11KV_FUSE_15K", rated_kv=11, rated_current_a=15),
            _eq(E.FUSE, "11KV_FUSE_65K", rated_kv=11, rated_current_a=65),
            _eq(E.SHUNT_CAPACITOR, "11KV_3P_300KVAR", rated_kv=11, phases=3, params={"kvar": 300}),
            _eq(E.SHUNT_CAPACITOR, "11KV_3P_600KVAR", rated_kv=11, phases=3, params={"kvar": 600}),
            # never offered for new equipment: a placeholder and a record made up by an importer
            _eq(E.TRANSFORMER, "DEFAULT", rated_kva=1, rated_kv=11, params={"primary_kv": 11}),
            _eq(E.BREAKER, "11KV_BREAKER_1A", rated_kv=11, rated_current_a=1, params={"assumed": True}),
        ]
    )


def feeder(code: str = "FDR", *, positions: bool = True) -> FeederNetwork:
    """A breaker, two branches, and a transformer with its load; without map positions when asked."""
    at = {
        "N0": (77.20, 28.60),
        "N1": (77.203, 28.60),
        "N2": (77.203, 28.602),
        "N3": (77.206, 28.60),
        "N4": (77.203, 28.6021),
    }
    names = {"N0": "RIVERSIDE"}
    line, sections = DeviceType.OVERHEAD_LINE, ("S1", "S2", "S3", "S4")
    ends = dict(zip(sections, (("N0", "N1"), ("N1", "N2"), ("N1", "N3"), ("N2", "N4")), strict=True))
    start, end = DeviceLocation.FROM, DeviceLocation.TO

    def device(id_: str, dtype: DeviceType, section: str, record: str | None, **more: Any) -> Device:
        return Device(id=id_, type=dtype, section_id=section, equipment_id=record, **more)

    return FeederNetwork(
        feeder_code=code,
        head_node_id="N0",
        source=Source(id="SRC", node_id="N0", kvll=11.0),
        nodes=[Node(id=n, label=names.get(n), lonlat=at[n] if positions else None) for n in at],
        sections=[Section(id=s, from_node=ends[s][0], to_node=ends[s][1]) for s in sections],
        devices=[
            device("S1", line, "S1", "11KV_3P_AL_120MM2_BARE", length_m=300),
            device("BRK-1", DeviceType.BREAKER, "S1", "11KV_BREAKER_630A", location=start),
            device("S2", line, "S2", "11KV_3P_AL_50MM2_BARE", length_m=220),
            device("FU-9", DeviceType.FUSE, "S2", "11KV_FUSE_65K", location=start),
            device(
                "TR-7", DeviceType.TRANSFORMER, "S2", "3P_11/0.4KV_630KVA", location=end, label="School road"
            ),
            device("S3", line, "S3", "11KV_3P_AL_120MM2_BARE", length_m=290),
            device("LD-1", DeviceType.SPOT_LOAD, "S4", None, location=end),
        ],
        loads=[CustomerLoad(device_id="LD-1", customer_id="C1", kva=300, power_factor_pct=90)],
    )


def town(code: str = "FDR") -> FeederNetwork:
    """:func:`feeder` with three more branches: 4 transformers (630, 250, 100, 100 kVA), 4 loads (300, 120, 40, 60 kVA), one of
    two switches open, and lines of 300, 220, 290, 450, 180 and 600 m."""
    net, line, start, end = feeder(code), DeviceType.OVERHEAD_LINE, DeviceLocation.FROM, DeviceLocation.TO
    at = {"N5": (77.21, 28.60), "N6": (77.21, 28.6001), "N7": (77.206, 28.602), "N8": (77.206, 28.6021),
          "N9": (77.206, 28.595), "N10": (77.206, 28.5949), "N11": (77.2061, 28.595)}  # fmt: skip
    ends = {"S5": ("N3", "N5"), "S6": ("N5", "N6"), "S7": ("N3", "N7"), "S8": ("N7", "N8"),
            "S9": ("N3", "N9"), "S10": ("N9", "N10"), "S11": ("N9", "N11")}  # fmt: skip

    def device(id_: str, dtype: DeviceType, section: str, record: str | None, **more: Any) -> Device:
        return Device(id=id_, type=dtype, section_id=section, equipment_id=record, **more)

    dt, load, switch, bare = (
        DeviceType.TRANSFORMER,
        DeviceType.SPOT_LOAD,
        DeviceType.SWITCH,
        "11KV_3P_AL_50MM2_BARE",
    )
    more = [
        device("S5", line, "S5", bare, length_m=450),
        device("SW-1", switch, "S5", "11KV_LOAD_BREAK_SWITCH_630A", location=start),
        device("TR-8", dt, "S5", "3P_11/0.4KV_250KVA", location=end, label="Market"),
        device("LD-2", load, "S6", None, location=end),
        device("S7", line, "S7", bare, length_m=180),
        device("SW-2", switch, "S7", "11KV_KNIFE_SWITCH_400A", location=start, state=SwitchState.OPEN),
        device("TR-10", dt, "S7", "3P_11/0.4KV_100KVA", location=end),
        device("LD-4", load, "S8", None, location=end),
        device("S9", line, "S9", bare, length_m=600),
        device("TR-9", dt, "S9", "3P_11/0.4KV_100KVA", location=end),
        device("LD-3", load, "S10", None, location=end),
        device("PV-1", DeviceType.PV, "S11", None, location=end, attributes={"kw": 50}),
    ]
    kva = {"LD-2": 120, "LD-3": 40, "LD-4": 60}
    return net.model_copy(
        update={
            "nodes": [*net.nodes, *(Node(id=n, lonlat=at[n]) for n in at)],
            "sections": [
                *net.sections,
                *(Section(id=s, from_node=a, to_node=b) for s, (a, b) in ends.items()),
            ],
            "devices": [*net.devices, *more],
            "loads": [
                *net.loads,
                *(
                    CustomerLoad(device_id=d, customer_id=d, kva=v, power_factor_pct=90)
                    for d, v in kva.items()
                ),
            ],
        }
    )


def empty(code: str = "NEW") -> FeederNetwork:
    """A feeder with nothing but its start."""
    return FeederNetwork(
        feeder_code=code,
        head_node_id="H",
        source=Source(id="SRC", node_id="H", kvll=11.0),
        nodes=[Node(id="H", lonlat=(77.2, 28.6))],
    )
