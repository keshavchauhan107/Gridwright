"""PV, battery (BESS) and generator device types: enums, attribute convention, rules, views and applying a Grid
Study ``add_der`` recommendation to the stored network."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from gridwright.cim.export_rdf import check_export, feeder_to_rdf
from gridwright.cim.mapping import DEVICE_CLASS, feeder_to_cim
from gridwright.cim.ontology import cim_classes
from gridwright.domain.commands import apply_batch, parse_commands
from gridwright.domain.der import DER_TYPES, rating_problems
from gridwright.domain.enums import DeviceLocation, DeviceType, EquipmentType, SwitchState
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section, Source
from gridwright.rules.base import RuleContext
from gridwright.rules.engine import validate
from gridwright.services.geojson import feeder_to_geojson
from gridwright.services.study_apply import NOT_REPRESENTABLE, commands_for
from gridwright.sld.document import device_kind
from gridwright.sld.layout import auto_layout
from gridwright.sld.sync import plan

REPO = Path(__file__).resolve().parents[3]
LIBRARY = EquipmentLibrary(
    items=[
        Equipment(type=EquipmentType.CABLE, id="CABLE", rated_kv=11, phases=3, rated_current_a=300),
        Equipment(type=EquipmentType.BREAKER, id="CB", rated_kv=11, phases=3, rated_current_a=630),
        Equipment(type=EquipmentType.SWITCH, id="SW", rated_kv=11, phases=3, rated_current_a=400),
        Equipment(
            type=EquipmentType.TRANSFORMER, id="DT100", rated_kv=11, phases=3, rated_kva=100,
            params={"primary_kv": 11.0, "secondary_kv": 0.433},
        ),
    ]
)  # fmt: skip


def feeder() -> FeederNetwork:
    """N0 -CB/cable- N1 -cable- N2 -DT- N3 -load- N4; N1 -open switch- N5 (de-energised)."""
    return FeederNetwork(
        feeder_code="DER-11KV-000001",
        head_node_id="N0",
        source=Source(id="SRC", node_id="N0"),
        nodes=[Node(id=f"N{i}", lonlat=(77.0 + i * 0.001, 28.0)) for i in range(6)],
        sections=[
            Section(id="S1", from_node="N0", to_node="N1"),
            Section(id="S2", from_node="N1", to_node="N2"),
            Section(id="S3", from_node="N2", to_node="N3"),
            Section(id="S4", from_node="N3", to_node="N4"),
            Section(id="S5", from_node="N1", to_node="N5"),
        ],
        devices=[
            Device(id="CB1", type=DeviceType.BREAKER, section_id="S1", equipment_id="CB", location=DeviceLocation.FROM),
            Device(id="L1", type=DeviceType.CABLE, section_id="S1", equipment_id="CABLE", length_m=200),
            Device(id="L2", type=DeviceType.CABLE, section_id="S2", equipment_id="CABLE", length_m=100),
            Device(id="DT1", type=DeviceType.TRANSFORMER, section_id="S3", equipment_id="DT100", location=DeviceLocation.TO),
            Device(id="LD1", type=DeviceType.SPOT_LOAD, section_id="S4", location=DeviceLocation.TO),
            Device(id="SW5", type=DeviceType.SWITCH, section_id="S5", equipment_id="SW", location=DeviceLocation.FROM,
                   state=SwitchState.OPEN),
        ],
        loads=[CustomerLoad(device_id="LD1", customer_id="C1", kva=60, power_factor_pct=90)],
    )  # fmt: skip


def apply(net: FeederNetwork, edits: list[dict[str, Any]]) -> tuple[FeederNetwork, list[str], list[str]]:
    cmds, done, skipped = commands_for(net, edits, LIBRARY)
    new, _ = apply_batch(net, parse_commands(cmds))
    return new, done, skipped


def messages(net: FeederNetwork, rule_id: str) -> list[str]:
    return [f.message for f in validate(RuleContext(net=net, library=LIBRARY), [rule_id]).findings]


def der(net: FeederNetwork) -> list[Device]:
    return [d for d in net.devices if d.type in DER_TYPES]


# ------------------------------------------------------------------------------------------ types and schema
def test_device_types_and_cyme_codes() -> None:
    assert {t.value for t in DER_TYPES} == {"pv", "bess", "generator"}
    assert all(t.is_der and not (t.is_conductor or t.is_switching) for t in DER_TYPES)
    assert not any(t.is_der for t in DeviceType if t not in DER_TYPES)
    assert DeviceType.PV.cyme_code == 45 and DeviceType.BESS.cyme_code == 80
    assert DeviceType.GENERATOR.cyme_code is None  # no confirmed CYME code
    assert DeviceType.from_cyme(45) is DeviceType.PV and DeviceType.from_cyme(80) is DeviceType.BESS
    assert DeviceType.SPOT_LOAD.cyme_code == 20 and DeviceType.from_cyme(17) is DeviceType.SHUNT_CAPACITOR
    with pytest.raises(ValueError, match="Unsupported CYME"):
        DeviceType.from_cyme(99)
    assert all(EquipmentType.for_device(t) is None for t in DER_TYPES)  # ratings live in attributes


def test_schema_lists_the_types_and_the_grid_study_copy_is_identical() -> None:
    published = json.loads(
        (REPO / "docs" / "nahb-schema" / "network.schema.json").read_text(encoding="utf-8")
    )
    assert {"pv", "bess", "generator"} <= set(published["$defs"]["DeviceType"]["enum"])
    vendored = REPO / "gridwright-study" / "schema" / "network.schema.json"
    if vendored.exists():
        assert json.loads(vendored.read_text(encoding="utf-8")) == published


def test_rating_problems() -> None:
    def dev(t: DeviceType, **a: Any) -> Device:
        return Device(id="X", type=t, section_id="S", attributes=a)

    assert rating_problems(dev(DeviceType.PV, kw=100)) == []
    assert rating_problems(dev(DeviceType.PV, kw=100, kva=110, pf=0.95, control_mode="volt_var")) == []
    assert rating_problems(dev(DeviceType.GENERATOR, kw=500, pf=-0.9)) == []
    assert rating_problems(dev(DeviceType.BESS, kw=500, kwh=1000, soc_min_pct=10, soc_max_pct=90)) == []
    assert rating_problems(dev(DeviceType.PV))[0].startswith("kW rating")
    assert rating_problems(dev(DeviceType.PV, kw=0))
    assert rating_problems(dev(DeviceType.PV, kw="many"))
    assert any("below the kW" in p for p in rating_problems(dev(DeviceType.PV, kw=100, kva=50)))
    assert any("power factor" in p for p in rating_problems(dev(DeviceType.PV, kw=100, pf=0)))
    assert any("control mode" in p for p in rating_problems(dev(DeviceType.PV, kw=100, control_mode="magic")))
    assert any("kwh" in p for p in rating_problems(dev(DeviceType.BESS, kw=100)))
    assert any(
        "state-of-charge" in p
        for p in rating_problems(dev(DeviceType.BESS, kw=1, kwh=2, soc_min_pct=90, soc_max_pct=20))
    )
    assert any(
        "24 hourly" in p for p in rating_problems(dev(DeviceType.BESS, kw=1, kwh=2, dispatch_mode="schedule"))
    )


# ------------------------------------------------------------------------------------------ study_apply
def test_add_der_is_no_longer_skipped_and_the_rest_still_is() -> None:
    assert "add_der" not in NOT_REPRESENTABLE
    assert set(NOT_REPRESENTABLE) == {"scale_load", "add_load", "disable_element", "set_profile"}
    _, _, skipped = commands_for(
        feeder(), [{"op": "scale_load", "target": {"feeder": True}, "factor": 1.2}], LIBRARY
    )
    assert skipped and skipped[0].startswith("scale_load")


def test_add_pv_becomes_a_stub_section_with_the_device_at_its_end() -> None:
    net = feeder()
    edit = {"op": "add_der", "kind": "pv", "kw": 250, "pf": 0.95, "control": {"mode": "volt_var"},
            "at": {"node": "node:N2"}}  # fmt: skip
    cmds, done, skipped = commands_for(net, [edit], LIBRARY)
    assert skipped == [] and done == ["250 kW PV at N2 (volt-var)"]
    assert [c["op"] for c in cmds] == ["add_node", "add_section", "add_device"]
    node, section, device = cmds[0]["node"], cmds[1]["section"], cmds[2]["device"]
    assert node["id"] == "N2-PV1" and node["lonlat"] == pytest.approx([77.00203, 28.00003])
    assert section == {"id": "PV-N2-1", "from_node": "N2", "to_node": "N2-PV1", "phase": "ABC"}
    assert device == {"id": "PV-N2-1", "type": "pv", "section_id": "PV-N2-1", "location": "to",
                      "attributes": {"kw": 250.0, "pf": 0.95, "control_mode": "volt_var", "added_by": "gridwright-study"}}  # fmt: skip
    new, _ = apply_batch(net, parse_commands(cmds))
    pv = der(new)[0]
    assert pv.uid == "pv:PV-N2-1" and pv.location is DeviceLocation.TO and rating_problems(pv) == []


def test_add_battery_and_generator() -> None:
    net, done, skipped = apply(feeder(), [
        {"op": "add_der", "kind": "bess", "kw": -400, "kwh": 1600, "at": {"node": "N1"}},
        {"op": "add_der", "kind": "bess", "kw": 300, "at": {"node": "N1"}},
        {"op": "add_der", "kind": "bess", "kw": 200, "kwh": 400, "schedule": [0.0] * 12 + [200.0] * 12, "at": {"node": "N1"}},
        {"op": "add_der", "kind": "generator", "kw": 800, "kva": 1000, "pf": 0.9, "phases": "AB", "at": {"node": "N1"},
         "label": "Standby DG"},
    ])  # fmt: skip
    assert skipped == []
    assert done == ["400 kW battery at N1 (1600 kWh, charge)", "300 kW battery at N1 (600 kWh, discharge)",
                    "200 kW battery at N1 (400 kWh, schedule)", "800 kW generator at N1"]  # fmt: skip
    b1, b2, b3, gen = der(net)
    assert b1.attributes == {
        "kw": 400.0,
        "kwh": 1600.0,
        "dispatch_mode": "charge",
        "added_by": "gridwright-study",
    }
    assert b2.attributes["kwh"] == 600.0 and b2.attributes["dispatch_mode"] == "discharge"  # 2 h by default
    assert b3.attributes["dispatch_mode"] == "schedule" and len(b3.attributes["schedule"]) == 24
    assert len({b1.id, b2.id, b3.id, gen.id}) == 4 and gen.id == "GEN-N1-4" and gen.label == "Standby DG"
    assert gen.attributes == {"kw": 800.0, "kva": 1000.0, "pf": 0.9, "added_by": "gridwright-study"}
    assert next(s for s in net.sections if s.id == gen.section_id).phase.value == "AB"
    assert all(rating_problems(d) == [] for d in der(net))


def test_add_der_needs_a_node_and_a_kind() -> None:
    cmds, done, skipped = commands_for(feeder(), [
        {"op": "add_der", "kind": "pv", "kw": 100, "at": {"place": {"label": "school", "lonlat": [77, 28]}}},
        {"op": "add_der", "kind": "pv", "kw": 100, "at": {"node": "NOPE"}},
        {"op": "add_der", "kw": 100, "at": {"node": "N1"}},
    ], LIBRARY)  # fmt: skip
    assert cmds == [] and done == [] and len(skipped) == 3
    assert skipped[0] == "add_der: the pv needs a node of the network (not a place)"


def test_applying_twice_does_not_clash() -> None:
    edit = {"op": "add_der", "kind": "pv", "kw": 100, "at": {"node": "N2"}}
    once, _, _ = apply(feeder(), [edit])
    twice, _, skipped = apply(once, [edit])
    assert skipped == [] and [d.id for d in der(twice)] == ["PV-N2-1", "PV-N2-2"]


# ------------------------------------------------------------------------------------------ rules
def test_applied_der_validates_cleanly() -> None:
    net, _, _ = apply(feeder(), [{"op": "add_der", "kind": "pv", "kw": 50, "at": {"node": "N4"}},
                                 {"op": "add_der", "kind": "bess", "kw": 20, "kwh": 40, "at": {"node": "N3"}}])  # fmt: skip
    report = validate(RuleContext(net=net, library=LIBRARY))
    rule_ids = {f.rule_id for f in report.findings}
    assert not rule_ids & {
        "DER-002",
        "DER-003",
        "TOPO-004",
        "TOPO-005",
        "TOPO-006",
        "TOPO-007",
        "TOPO-008",
    }, rule_ids
    assert not any("Rule could not be evaluated" in f.message for f in report.findings)


def test_der_002_ratings() -> None:
    net, _, _ = apply(
        feeder(), [{"op": "add_der", "kind": "bess", "kw": 20, "kwh": 40, "at": {"node": "N2"}}]
    )
    bad = [
        d.model_copy(update={"attributes": {"kw": 20}}) if d.type is DeviceType.BESS else d
        for d in net.devices
    ]
    msgs = messages(net.model_copy(update={"devices": bad}), "DER-002")
    assert len(msgs) == 1 and "energy capacity" in msgs[0] and msgs[0].startswith("bess BESS-N2-1")
    assert messages(net, "DER-002") == []


def test_der_003_de_energised() -> None:
    net, _, _ = apply(feeder(), [{"op": "add_der", "kind": "generator", "kw": 100, "at": {"node": "N5"}}])
    msgs = messages(net, "DER-003")
    assert len(msgs) == 1 and "de-energised" in msgs[0]
    findings = validate(RuleContext(net=net, library=LIBRARY), ["DER-003"]).findings
    assert findings[0].element_ids == ["generator:GEN-N5-1"]


def test_der_001_counts_der_devices_behind_a_transformer() -> None:
    small, _, _ = apply(feeder(), [{"op": "add_der", "kind": "pv", "kw": 50, "at": {"node": "N4"}}])
    assert messages(small, "DER-001") == []
    big, _, _ = apply(
        feeder(), [{"op": "add_der", "kind": "pv", "kw": 150, "kva": 160, "at": {"node": "N4"}}]
    )
    msgs = messages(big, "DER-001")
    assert len(msgs) == 1 and "160 kVA of DER behind transformer DT1" in msgs[0]


# ------------------------------------------------------------------------------------------ views and exports
@pytest.fixture
def with_all() -> FeederNetwork:
    net, _, _ = apply(feeder(), [
        {"op": "add_der", "kind": "pv", "kw": 50, "at": {"node": "N4"}},
        {"op": "add_der", "kind": "bess", "kw": 20, "kwh": 40, "at": {"node": "N2"}},
        {"op": "add_der", "kind": "generator", "kw": 100, "at": {"node": "N1"}},
    ])  # fmt: skip
    return net


def test_summary_geojson_and_sld(with_all: FeederNetwork) -> None:
    s = with_all.summary()
    assert s["devices"]["pv"] == 1 and s["der_kw"] == {"pv": 50.0, "bess": 20.0, "generator": 100.0}
    assert "der_kw" not in feeder().summary()
    fc = feeder_to_geojson(with_all)
    points = {f["id"]: f for f in fc["features"] if f["properties"].get("layer") == "device"}
    assert (
        points["pv:PV-N4-1"]["properties"]["kw"] == 50.0
        and points["bess:BESS-N2-2"]["properties"]["type"] == "bess"
    )
    sections = {
        f["properties"]["id"]: f["properties"]
        for f in fc["features"]
        if f["properties"].get("layer") == "section"
    }
    assert sections["GEN-N1-3"]["kind"] == "generator"
    assert [device_kind(d) for d in der(with_all)] == ["pv", "battery", "genset"]
    diagram = auto_layout(with_all, LIBRARY)
    kinds = {e.ref: e.kind for e in diagram.elements}
    assert (
        kinds["pv:PV-N4-1"] == "pv"
        and kinds["bess:BESS-N2-2"] == "battery"
        and kinds["generator:GEN-N1-3"] == "genset"
    )
    battery = next(e for e in diagram.elements if e.ref == "bess:BESS-N2-2")
    assert battery.params == {"E": 40}
    assert not plan(with_all, diagram).commands  # the drawn diagram maps back onto the same network


def test_cim_export(with_all: FeederNetwork) -> None:
    assert {"PowerElectronicsConnection", "SynchronousMachine", "PhotoVoltaicUnit", "BatteryUnit"} <= set(
        cim_classes()
    )
    assert set(DEVICE_CLASS.values()) <= set(cim_classes())
    model = feeder_to_cim(with_all, LIBRARY)
    counts = model.counts()
    assert counts["PowerElectronicsConnection"] == 2 and counts["SynchronousMachine"] == 1
    assert counts["PhotoVoltaicUnit"] == 1 and counts["BatteryUnit"] == 1
    xml, report = feeder_to_rdf(model)
    assert report.valid, report.problems
    assert check_export(xml).valid
    assert "PowerElectronicsConnection.p" in xml and "BatteryUnit.ratedE" in xml
    cim_findings = validate(
        RuleContext(net=with_all, library=LIBRARY), ["CIM-001", "CIM-007", "CIM-009"]
    ).findings
    assert cim_findings == []
