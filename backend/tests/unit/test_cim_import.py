"""CIM terminal-export importer: a small synthetic circuit, and the real training data when present."""

from __future__ import annotations

from pathlib import Path

import pytest

from gridwright.domain.enums import DeviceType, NetworkMode, Phase, SwitchState
from gridwright.importers.cim import CimImportResult, feeder_code, import_cim
from gridwright.rules.base import RuleContext, RuleParams
from gridwright.rules.engine import validate
from tests.fixtures.cim_export import MRID


@pytest.fixture
def imported(cim_export: Path) -> CimImportResult:
    return import_cim(cim_export)


def test_feeder_code_follows_the_naming_rule() -> None:
    assert feeder_code("CKT_9024_07660", 17.28) == "CIM9024-17.28KV-007660"
    assert feeder_code("CKT_9057_21019", 4.16) == "CIM9057-4.16KV-021019"


def test_hierarchy_and_source(imported: CimImportResult) -> None:
    (feeder,) = imported.hierarchy.feeders
    assert feeder.code == "CIM100-17.28KV-000042" and feeder.name == "ALPHA"
    assert feeder.voltage_kv == 17.28 and feeder.substation_code == "CIMREF-17.28KV"
    assert feeder.aliases == ("CKT_100_00042", MRID)
    assert feeder.mode is NetworkMode.SCHEMATIC  # only part of the nodes are located
    net = imported.networks[0]
    assert net.head_node_id == "cbr_1" and net.source is not None and net.source.kvll == 17.28
    assert net.source.impedance is not None and net.source.impedance.x1 == pytest.approx(2.971, abs=1e-3)
    assert imported.feeder_mrids == {feeder.code: MRID}


def test_devices_and_attributes(imported: CimImportResult) -> None:
    net = imported.networks[0]
    by_id = {d.id: d for d in net.devices}
    assert by_id["BRK-1"].type is DeviceType.BREAKER
    assert by_id["LINE-1"].type is DeviceType.OVERHEAD_LINE and by_id["LINE-1"].length_m == 200
    assert by_id["CUT-1"].type is DeviceType.FUSE and by_id["XF-1"].type is DeviceType.TRANSFORMER
    tie = by_id["ALPHA$BRAVO_PS1$PS1"]
    assert tie.state is SwitchState.OPEN and tie.attributes["tie_to"] == "BRAVO"
    capacitor = by_id["CAP-1"]
    assert capacitor.attributes == {
        "cim_type": "CAPACITOR_BANK",
        "control_mode": "switched",
        "v_on_pu": 0.975,
        "v_off_pu": 1.05,
    }
    load = by_id["XF-1_LOAD"]
    assert load.attributes["der"] == [{"id": "PV-1", "type": "photovoltaic", "kva": 20.0, "phase": "AC"}]
    (customer,) = net.loads
    assert customer.kva == pytest.approx(33.541, abs=1e-3) and customer.consumer_class == "RESIDENTIAL"
    nodes = {n.id: n for n in net.nodes}
    assert nodes["-8888881"].lonlat == (-118.1, 33.9) and nodes["10"].lonlat == (-118.102, 33.9)
    assert nodes["12"].label == "Endbell"
    line = next(s for s in net.sections if s.id == "LINE-1")
    assert line.vertices == [(-118.101, 33.9)]


def test_equipment_library(imported: CimImportResult) -> None:
    ids = {e.id for e in imported.library.items}
    assert "CIM-OH-280A-R0.7080-X0.5030-3P" in ids
    assert "CIM-XF-50KVA-16.34/240V-2P-Dyn1" in ids
    xf = next(e for e in imported.library.items if e.id == "CIM-XF-50KVA-16.34/240V-2P-Dyn1")
    assert xf.params["secondary_kv"] == 0.24 and xf.params["lv_connection"] == "Yg"
    assert all(e.source == "cim" for e in imported.library.items)


def test_cabinet_inherits_the_feeding_phase(imported: CimImportResult) -> None:
    cabinet = next(s for s in imported.networks[0].sections if s.id == "CAB-1")
    assert cabinet.phase is Phase.AC
    issue = imported.report.issue("CIM_PHASE_INHERITED")
    assert issue is not None and issue.count == 1


def test_imported_feeder_passes_the_structural_rules(imported: CimImportResult) -> None:
    feeder = imported.hierarchy.feeders[0]
    ctx = RuleContext(
        net=imported.networks[0], library=imported.library, feeder=feeder, params=RuleParams(nominal_kv=17.28)
    )
    report = validate(ctx)
    errors = {f.rule_id for f in report.findings if f.severity.value == "error"}
    assert errors.isdisjoint(
        {"TOPO-001", "TOPO-002", "TOPO-003", "TOPO-004", "TOPO-008", "PH-001", "CIM-001", "CIM-006"}
    ), report.findings
    assert "PROT-001" not in errors and "VOLT-002" not in errors
