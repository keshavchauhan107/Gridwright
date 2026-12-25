"""The rules derived from the CIM reference feeders (rules/cim_practice.py), on a small hand-built feeder."""

from __future__ import annotations

from typing import Any

import pytest

from gridwright.domain.enums import DeviceLocation, DeviceType, EquipmentType, Phase, SwitchState
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section, Source
from gridwright.rules.base import RuleContext
from gridwright.rules.engine import validate

LIBRARY = EquipmentLibrary(
    items=[
        Equipment(
            type=EquipmentType.CABLE,
            id="CABLE",
            rated_kv=11,
            phases=3,
            rated_current_a=300,
            params={"r1_ohm_per_km": 0.2, "x1_ohm_per_km": 0.1, "r0_ohm_per_km": 0.6, "x0_ohm_per_km": 0.08},
        ),
        Equipment(type=EquipmentType.BREAKER, id="CB", rated_kv=11, phases=3, rated_current_a=630),
        Equipment(type=EquipmentType.RECLOSER, id="RC", rated_kv=11, phases=3, rated_current_a=400),
        Equipment(type=EquipmentType.FUSE, id="F40", rated_kv=11, phases=3, rated_current_a=40),
        Equipment(type=EquipmentType.FUSE, id="F10", rated_kv=11, phases=3, rated_current_a=10),
        Equipment(
            type=EquipmentType.TRANSFORMER,
            id="DT100",
            rated_kv=11,
            phases=3,
            rated_kva=100,
            params={
                "primary_kv": 11.0,
                "secondary_kv": 0.433,
                "vector_group": "Dyn11",
                "hv_connection": "D",
                "lv_connection": "Yg",
            },
        ),
        Equipment(
            type=EquipmentType.SHUNT_CAPACITOR, id="CAP300", rated_kv=11, phases=3, params={"kvar": 300}
        ),
    ]
)


def feeder() -> FeederNetwork:
    """source N0 -CB- N1 -fuse/cable- N2 -DT- N3 -load- N4"""
    sections = [
        Section(id="S1", from_node="N0", to_node="N1"),
        Section(id="S2", from_node="N1", to_node="N2"),
        Section(id="S3", from_node="N2", to_node="N3"),
        Section(id="S4", from_node="N3", to_node="N4"),
    ]
    devices = [
        Device(
            id="CB1",
            type=DeviceType.BREAKER,
            section_id="S1",
            equipment_id="CB",
            location=DeviceLocation.FROM,
        ),
        Device(id="L1", type=DeviceType.CABLE, section_id="S1", equipment_id="CABLE", length_m=200),
        Device(
            id="FU1", type=DeviceType.FUSE, section_id="S2", equipment_id="F10", location=DeviceLocation.FROM
        ),
        Device(id="L2", type=DeviceType.CABLE, section_id="S2", equipment_id="CABLE", length_m=50),
        Device(
            id="DT1",
            type=DeviceType.TRANSFORMER,
            section_id="S3",
            equipment_id="DT100",
            location=DeviceLocation.TO,
        ),
        Device(id="LD1", type=DeviceType.SPOT_LOAD, section_id="S4", location=DeviceLocation.TO),
    ]
    return FeederNetwork(
        feeder_code="TEST-11KV-000001",
        head_node_id="N0",
        source=Source(id="SRC", node_id="N0"),
        nodes=[Node(id=f"N{i}") for i in range(5)],
        sections=sections,
        devices=devices,
        loads=[CustomerLoad(device_id="LD1", customer_id="C1", kva=60, power_factor_pct=90)],
    )


def findings(net: FeederNetwork, rule_id: str, library: EquipmentLibrary = LIBRARY) -> list[str]:
    report = validate(RuleContext(net=net, library=library), [rule_id])
    return [f.message for f in report.findings]


def with_devices(net: FeederNetwork, *devices: Device, drop: tuple[str, ...] = ()) -> FeederNetwork:
    kept = [d for d in net.devices if d.id not in drop]
    return net.model_copy(update={"devices": [*kept, *devices]})


def with_section(net: FeederNetwork, section: Section, *devices: Device) -> FeederNetwork:
    nodes = {n.id for n in net.nodes}
    extra = [Node(id=n) for n in (section.from_node, section.to_node) if n not in nodes]
    return net.model_copy(
        update={
            "nodes": [*net.nodes, *extra],
            "sections": [*net.sections, section],
            "devices": [*net.devices, *devices],
        }
    )


NEW_RULES = (
    "TOPO-007",
    "TOPO-008",
    "PROT-005",
    "PROT-006",
    "EQP-003",
    "EQP-004",
    "CAP-001",
    "CAP-002",
    "DER-001",
    "CIM-010",
)


@pytest.mark.parametrize("rule_id", NEW_RULES)
def test_reference_feeder_is_clean(rule_id: str) -> None:
    assert findings(feeder(), rule_id) == []


def test_end_device_fed_from_its_load_side() -> None:
    net = feeder()
    reversed_s2 = net.model_copy(
        update={
            "sections": [
                s.model_copy(update={"from_node": "N2", "to_node": "N1"}) if s.id == "S2" else s
                for s in net.sections
            ]
        }
    )
    assert findings(reversed_s2, "TOPO-007") == [
        "1 end-located device(s) are fed from their load side: fuse:FU1"
    ]
    # CYME keeps the feeding side per device: a device that names its upstream node is fine
    fixed = with_devices(
        reversed_s2,
        Device(
            id="FU1",
            type=DeviceType.FUSE,
            section_id="S2",
            equipment_id="F10",
            location=DeviceLocation.TO,
            normal_feeding_node="N1",
        ),
        drop=("FU1",),
    )
    assert findings(fixed, "TOPO-007") == []


def test_medium_voltage_beyond_transformer() -> None:
    net = with_section(
        feeder(),
        Section(id="S5", from_node="N3", to_node="N5"),
        Device(id="L5", type=DeviceType.CABLE, section_id="S5", equipment_id="CABLE", length_m=30),
    )
    assert findings(net, "TOPO-008") == [
        "1 medium-voltage device(s) (cable) are fed from the secondary of transformer DT1"
    ]


def test_step_down_transformer_may_feed_medium_voltage() -> None:
    library = EquipmentLibrary(items=list(LIBRARY.items))
    library.add(
        LIBRARY.get(EquipmentType.TRANSFORMER, "DT100").model_copy(  # type: ignore[union-attr]
            update={"params": {"primary_kv": 33.0, "secondary_kv": 11.0}}
        )
    )
    net = with_section(
        feeder(),
        Section(id="S5", from_node="N3", to_node="N5"),
        Device(id="L5", type=DeviceType.CABLE, section_id="S5", equipment_id="CABLE", length_m=30),
    )
    assert findings(net, "TOPO-008", library) == []


def test_recloser_below_a_fuse() -> None:
    net = with_devices(
        feeder(),
        Device(
            id="RC1",
            type=DeviceType.RECLOSER,
            section_id="S3",
            equipment_id="RC",
            location=DeviceLocation.FROM,
        ),
    )
    assert findings(net, "PROT-005") == ["recloser RC1 is downstream of fuse FU1"]


def test_series_fuses_must_decrease() -> None:
    net = with_devices(
        feeder(),
        Device(
            id="FU2", type=DeviceType.FUSE, section_id="S3", equipment_id="F40", location=DeviceLocation.FROM
        ),
    )
    assert findings(net, "PROT-006") == ["Fuse FU2 (40 A) is larger than fuse FU1 (10 A) upstream of it"]


def _library_with(item: Equipment) -> EquipmentLibrary:
    library = EquipmentLibrary(items=list(LIBRARY.items))
    library.add(item)
    return library


def test_non_standard_transformer_rating() -> None:
    dt = LIBRARY.get(EquipmentType.TRANSFORMER, "DT100")
    assert dt is not None
    library = _library_with(dt.model_copy(update={"rated_kva": 123.0}))
    assert findings(feeder(), "EQP-003", library) == [
        "1 transformer(s) use DT100 rated 123 kVA, not a preferred rating"
    ]


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"r1_ohm_per_km": 0.00001, "x1_ohm_per_km": 0.1}, "R1 1e-05 ohm/km"),
        ({"r1_ohm_per_km": 0.3, "x1_ohm_per_km": 0.1, "r0_ohm_per_km": 0.1}, "R0 0.1 below R1 0.3 ohm/km"),
    ],
)
def test_implausible_line_impedance(params: dict[str, Any], expected: str) -> None:
    cable = LIBRARY.get(EquipmentType.CABLE, "CABLE")
    assert cable is not None
    library = _library_with(cable.model_copy(update={"params": params}))
    (message,) = findings(feeder(), "EQP-004", library)
    assert expected in message


def _capacitor(**attributes: Any) -> Device:
    return Device(
        id="CP1",
        type=DeviceType.SHUNT_CAPACITOR,
        section_id="S2",
        equipment_id="CAP300",
        location=DeviceLocation.TO,
        attributes=attributes,
    )


@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        ({"v_on_pu": 0.98, "v_off_pu": 1.04}, []),
        (
            {"v_on_pu": 1.05, "v_off_pu": 0.98},
            ["Capacitor CP1 switches on at 1.05 pu, not below its switch-off voltage 0.98 pu"],
        ),
        (
            {"v_on_pu": 0.85, "v_off_pu": 1.04},
            ["Capacitor CP1 thresholds 0.85/1.04 pu are outside 0.9-1.1 pu"],
        ),
        ({}, []),
    ],
)
def test_capacitor_control_settings(attributes: dict[str, Any], expected: list[str]) -> None:
    assert findings(with_devices(feeder(), _capacitor(**attributes)), "CAP-001") == expected


def test_capacitor_over_compensation() -> None:
    net = with_devices(feeder(), _capacitor())  # 300 kvar against 60 kVA at pf 0.9 (26 kvar)
    assert findings(net, "CAP-002") == [
        "300 kvar of capacitors exceed the 26 kvar reactive demand of the feeder"
    ]


def test_der_above_transformer_rating() -> None:
    load = Device(
        id="LD1",
        type=DeviceType.SPOT_LOAD,
        section_id="S4",
        location=DeviceLocation.TO,
        attributes={"der": [{"id": "PV1", "type": "photovoltaic", "kva": 80}, {"id": "PV2", "kva": 40}]},
    )
    net = with_devices(feeder(), load, drop=("LD1",))
    assert findings(net, "DER-001") == ["120 kVA of DER behind transformer DT1 (100 kVA) is 1.2x its rating"]


def test_winding_connections_match_vector_group() -> None:
    dt = LIBRARY.get(EquipmentType.TRANSFORMER, "DT100")
    assert dt is not None
    library = _library_with(dt.model_copy(update={"params": {**dt.params, "lv_connection": "D"}}))
    assert findings(feeder(), "CIM-010", library) == [
        "DT100: LV winding is delta but Dyn11 says wye (1 device(s))"
    ]


def test_open_tie_and_disabled_state_do_not_confuse_rules() -> None:
    tie = Device(
        id="SW9",
        type=DeviceType.SWITCH,
        section_id="S9",
        location=DeviceLocation.FROM,
        state=SwitchState.OPEN,
    )
    net = with_section(feeder(), Section(id="S9", from_node="N1", to_node="X9", phase=Phase.ABC), tie)
    for rule_id in NEW_RULES:
        assert findings(net, rule_id) == [], rule_id
