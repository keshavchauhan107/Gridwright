from __future__ import annotations

from typing import Any

import pytest

from gridwright.analysis.loadflow import run_load_flow
from gridwright.design.builder import BuildResult
from gridwright.domain.commands import apply_batch, parse_commands
from gridwright.domain.enums import DeviceType, EquipmentType, NetworkMode, Phase
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section
from gridwright.rules.base import RuleContext, RuleParams
from gridwright.rules.engine import catalogue, validate, validate_hierarchy
from tests.conftest import build


def run(net: FeederNetwork, lib: EquipmentLibrary, *ids: str, **ctx: Any) -> list[str]:
    report = validate(RuleContext(net=net, library=lib, **ctx), list(ids) or None)
    return [f.rule_id for f in report.findings]


def edit(net: FeederNetwork, *cmds: dict[str, Any]) -> FeederNetwork:
    return apply_batch(net, parse_commands(list(cmds)))[0]


def test_catalogue_complete() -> None:
    ids = {r.id for r in catalogue()}
    assert {"TOPO-001", "TOPO-003", "PH-001", "PROT-002", "PROT-003", "LOAD-001", "VD-001", "GEO-002"} <= ids
    assert len(ids) >= 24


def test_generated_feeders_are_clean(library: EquipmentLibrary) -> None:
    for strategy in ("hvds_1p", "three_phase"):
        for mode in ("geo", "schematic"):
            r = build(library, dt_strategy=strategy, mode=mode)
            report = validate(
                RuleContext(
                    net=r.network,
                    library=library,
                    feeder=r.feeder,
                    load_flow=run_load_flow(r.network, library),
                )
            )
            assert report.counts["error"] == 0, report.findings
            assert report.counts["warning"] == 0, report.findings


class TestTopology:
    def test_missing_head_and_source(self, built: BuildResult, library: EquipmentLibrary) -> None:
        net = built.network.model_copy(update={"source": None})
        assert "TOPO-001" in run(net, library, "TOPO-001")
        net = built.network.model_copy(update={"head_node_id": "nowhere"})
        assert "TOPO-001" in run(net, library, "TOPO-001")

    def test_island_and_loop(self, built: BuildResult, library: EquipmentLibrary) -> None:
        net = built.network
        island = edit(
            net,
            {"op": "add_node", "node": {"id": "I1"}},
            {"op": "add_node", "node": {"id": "I2"}},
            {"op": "add_section", "section": {"id": "IS", "from_node": "I1", "to_node": "I2"}},
        )
        assert "TOPO-002" in run(island, library, "TOPO-002")
        nodes = [n.id for n in net.nodes]
        looped = edit(
            net, {"op": "add_section", "section": {"id": "LP", "from_node": nodes[3], "to_node": nodes[9]}}
        )
        assert run(looped, library, "TOPO-003") == ["TOPO-003"]

    def test_dead_end(self, built: BuildResult, library: EquipmentLibrary) -> None:
        net = edit(
            built.network,
            {"op": "add_node", "node": {"id": "D1"}},
            {
                "op": "add_section",
                "section": {"id": "DS", "from_node": built.network.head_node_id, "to_node": "D1"},
            },
        )
        assert "TOPO-005" in run(net, library, "TOPO-005")

    def test_de_energised_transformer(self, built: BuildResult, library: EquipmentLibrary) -> None:
        net = built.network
        trunk_breaker = net.devices_of_type(DeviceType.BREAKER)[0]
        opened = edit(
            net, {"op": "update_device", "type": "breaker", "id": trunk_breaker.id, "state": "open"}
        )
        assert "TOPO-006" in run(opened, library, "TOPO-006")

    def test_tie_must_lead_somewhere(self, library: EquipmentLibrary) -> None:
        r = build(library, tie={"to_feeder": "OTHER"})
        assert "TIE-001" in run(r.network, library, "TIE-001", other_feeder_nodes={"OTHER": {"X"}})
        tie_node = next(n.id for n in r.network.nodes if n.id.startswith("OTHER"))
        assert run(r.network, library, "TIE-001", other_feeder_nodes={"OTHER": {tie_node}}) == []


class TestPhaseVoltage:
    def test_phase_continuity_with_fix(self, built: BuildResult, library: EquipmentLibrary) -> None:
        net = built.network
        g_tap = next(d for d in net.devices if d.type is DeviceType.FUSE)
        load_device = next(d for d in net.devices if d.type is DeviceType.SPOT_LOAD)
        load_section = load_device.section_id
        bad = edit(net, {"op": "update_section", "id": load_section, "phase": "ABC"})
        report = validate(RuleContext(net=bad, library=library), ["PH-001"])
        assert [f.rule_id for f in report.findings] == ["PH-001"]
        fixed = edit(bad, *report.findings[0].fix or [])
        assert run(fixed, library, "PH-001") == []
        assert g_tap.section_id != load_section

    def test_imbalance(self, library: EquipmentLibrary) -> None:
        r = build(library, dt_count=6)
        net = r.network
        taps = [s for s in net.sections if s.phase in (Phase.B, Phase.C)]
        cmds = [{"op": "update_section", "id": s.id, "phase": "A"} for s in taps]
        assert "PH-002" in run(edit(net, *cmds), library, "PH-002")

    def test_conductor_rating_and_transformer_voltage(self, built: BuildResult) -> None:
        lib = EquipmentLibrary(items=[*built_library_items(built)])
        lib.add(
            Equipment(type=EquipmentType.CABLE, id="LV_CABLE", rated_kv=0.415, phases=3, rated_current_a=200)
        )
        lib.add(
            Equipment(
                type=EquipmentType.TRANSFORMER,
                id="33KV_DT",
                rated_kv=33,
                phases=3,
                rated_kva=100,
                params={"primary_kv": 33.0},
            )
        )
        net = built.network
        cable = next(d for d in net.devices if d.type is DeviceType.CABLE)
        dt = net.devices_of_type(DeviceType.TRANSFORMER)[0]
        bad = edit(
            net,
            {"op": "update_device", "type": "cable", "id": cable.id, "equipment_id": "LV_CABLE"},
            {"op": "update_device", "type": "transformer", "id": dt.id, "equipment_id": "33KV_DT"},
        )
        ids = run(bad, lib, "VOLT-001", "VOLT-002")
        assert "VOLT-001" in ids and "VOLT-002" in ids  # 3-phase DT on a 1-phase tap


def built_library_items(built: BuildResult) -> list[Equipment]:
    from gridwright.importers.cyme import InMemorySource
    from gridwright.importers.cyme.equipment import import_equipment
    from tests.fixtures.cyme_tables import EQUIPMENT_TABLES

    return import_equipment(InMemorySource(EQUIPMENT_TABLES)).items


class TestProtection:
    def test_feeder_breaker_required(self, built: BuildResult, library: EquipmentLibrary) -> None:
        cb = built.network.devices_of_type(DeviceType.BREAKER)[0]
        assert run(
            edit(built.network, {"op": "remove_device", "type": "breaker", "id": cb.id}), library, "PROT-001"
        ) == ["PROT-001"]

    def test_unprotected_transformer(self, built: BuildResult, library: EquipmentLibrary) -> None:
        fuse = built.network.devices_of_type(DeviceType.FUSE)[0]
        ids = run(
            edit(built.network, {"op": "remove_device", "type": "fuse", "id": fuse.id}), library, "PROT-002"
        )
        assert ids == ["PROT-002"]

    def test_fuse_sizing_with_fix(self, built: BuildResult, library: EquipmentLibrary) -> None:
        lib = EquipmentLibrary(items=list(library.items))
        lib.add(Equipment(type=EquipmentType.FUSE, id="11KV_3P_100A", rated_kv=11, rated_current_a=100))
        lib.add(Equipment(type=EquipmentType.FUSE, id="11KV_3P_8A", rated_kv=11, rated_current_a=8))
        fuse = built.network.devices_of_type(DeviceType.FUSE)[0]
        bad = edit(
            built.network,
            {"op": "update_device", "type": "fuse", "id": fuse.id, "equipment_id": "11KV_3P_100A"},
        )
        report = validate(RuleContext(net=bad, library=lib), ["PROT-003"])
        assert len(report.findings) == 1
        finding = report.findings[0]
        assert finding.fix and finding.fix[0]["equipment_id"] in {"11KV_3P_10A", "11KV_3P_8A"}
        assert run(edit(bad, *finding.fix), lib, "PROT-003") == []

    def test_switchgear_rating(self, built: BuildResult, library: EquipmentLibrary) -> None:
        lib = EquipmentLibrary(items=list(library.items))
        lib.add(Equipment(type=EquipmentType.SWITCH, id="TINY", rated_kv=11, rated_current_a=1))
        sw = built.network.devices_of_type(DeviceType.SWITCH)[0]
        bad = edit(
            built.network, {"op": "update_device", "type": "switch", "id": sw.id, "equipment_id": "TINY"}
        )
        assert "PROT-004" in run(bad, lib, "PROT-004")


class TestEquipmentAndLoading:
    def test_unknown_and_placeholder(self, built: BuildResult, library: EquipmentLibrary) -> None:
        cable = next(d for d in built.network.devices if d.type is DeviceType.CABLE)
        bad = edit(
            built.network, {"op": "update_device", "type": "cable", "id": cable.id, "equipment_id": "NOPE"}
        )
        assert run(bad, library, "EQP-001") == ["EQP-001"]
        placeholder = edit(
            built.network, {"op": "update_device", "type": "cable", "id": cable.id, "equipment_id": "NA"}
        )
        assert run(placeholder, library, "EQP-002") == ["EQP-002"]

    def test_overloads(self, built: BuildResult, library: EquipmentLibrary) -> None:
        load = built.network.loads[0]
        heavy = edit(
            built.network,
            {"op": "remove_load", "device_id": load.device_id, "customer_id": load.customer_id},
            {"op": "add_load", "load": {**load.model_dump(mode="json"), "kva": 9000}},
        )
        ids = run(heavy, library, "LOAD-001", "LOAD-002", "LOAD-003")
        assert {"LOAD-001", "LOAD-002", "LOAD-003"} <= set(ids)
        lf = run_load_flow(heavy, library)
        assert "LOAD-001" in run(heavy, library, "LOAD-001", load_flow=lf)

    def test_envelope(self, built: BuildResult, library: EquipmentLibrary) -> None:
        params = RuleParams(max_transformers=2, max_conductor_length_3p_m=100)
        assert run(built.network, library, "ENV-001", params=params) == ["ENV-001", "ENV-001"]

    def test_voltage_drop(self, library: EquipmentLibrary) -> None:
        r = build(library, mode="schematic", trunk_length_m=25_000, dt_count=30, target_load_kva=6000)
        lf = run_load_flow(r.network, library)
        assert lf.converged
        assert "VD-001" in run(
            r.network, library, "VD-001", load_flow=lf, params=RuleParams(max_voltage_drop_pct=1)
        )
        assert run(r.network, library, "VD-001") == []  # needs a load flow


class TestGeoAndNaming:
    def test_geo_rules(self, built: BuildResult, library: EquipmentLibrary) -> None:
        cable = next(d for d in built.network.devices if d.type is DeviceType.CABLE)
        bad = edit(built.network, {"op": "update_device", "type": "cable", "id": cable.id, "length_m": 9999})
        report = validate(RuleContext(net=bad, library=library), ["GEO-002"])
        assert [f.rule_id for f in report.findings] == ["GEO-002"]
        assert run(edit(bad, *report.findings[0].fix or []), library, "GEO-002") == []
        node = built.network.nodes[1]
        missing = edit(built.network, {"op": "update_node", "id": node.id, "clear_lonlat": True})
        assert run(missing, library, "GEO-001", feeder=built.feeder) == ["GEO-001"]
        schematic_feeder = built.feeder.model_copy(update={"mode": NetworkMode.SCHEMATIC})
        assert run(missing, library, "GEO-001", feeder=schematic_feeder) == []

    def test_naming(self, built: BuildResult, library: EquipmentLibrary) -> None:
        assert run(built.network, library, "NAME-001", feeder=built.feeder) == []
        odd = built.network.model_copy(update={"feeder_code": "my feeder"})
        assert run(odd, library, "NAME-001") == ["NAME-001"]


def test_broken_rule_does_not_stop_others(library: EquipmentLibrary) -> None:
    net = FeederNetwork(
        feeder_code="F",
        head_node_id="A",
        nodes=[Node(id="A")],
        sections=[],
        devices=[Device(id="L", type=DeviceType.SPOT_LOAD, section_id="missing")],
        loads=[CustomerLoad(device_id="L", customer_id="c", kva=1)],
    )
    report = validate(RuleContext(net=net, library=library))
    assert "TOPO-004" in {f.rule_id for f in report.findings}


def test_hierarchy_rule(cyme_result) -> None:
    assert validate_hierarchy(cyme_result.hierarchy) == []


@pytest.mark.parametrize("phase", [Phase.A, Phase.AB])
def test_section_current_by_phase(built: BuildResult, library: EquipmentLibrary, phase: Phase) -> None:
    ctx = RuleContext(net=built.network, library=library)
    sid = next(s.id for s in built.network.sections if s.phase is Phase.A)
    assert ctx.section_current_a(sid) > 0
    _ = Section(id="x", from_node="a", to_node="b", phase=phase)
