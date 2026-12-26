"""Importer for Brazilian utility databases (BDGD), on a made-up two-feeder substation."""

from __future__ import annotations

from typing import Any

import pytest
from gridwright.cim.export_rdf import feeder_to_rdf
from gridwright.cim.grid import grid_to_cim
from gridwright.cim.mapping import feeder_to_cim
from gridwright.core.errors import NotFoundError
from gridwright.domain.enums import DeviceLocation, DeviceType, EquipmentType, Phase, SwitchState
from gridwright.knowledge.profile import build_design_profile
from tools import backend_fixture

from gridwright_etl.sources.bdgd import BdgdImportResult, import_bdgd
from gridwright_etl.sources.bdgd.equipment import link_amps
from gridwright_etl.sources.bdgd.grid import centroid, distance_to_ring_m, inside
from tests.fixtures import bdgd_tables as tables

RV01, RV02 = "RVS-13.8KV-000001", "RVS-13.8KV-000002"


@pytest.fixture(scope="module")
def result() -> BdgdImportResult:
    return import_bdgd(tables.source(), ["RVS"])


def net(result: BdgdImportResult, code: str) -> Any:
    return next(n for n in result.networks if n.feeder_code == code)


def device(result: BdgdImportResult, kind: DeviceType, ident: str, code: str = RV01) -> Any:
    return next(d for d in net(result, code).devices if d.type is kind and d.id == ident)


def section(result: BdgdImportResult, ident: str, code: str = RV01) -> Any:
    return next(s for s in net(result, code).sections if s.id == ident)


def issues(result: BdgdImportResult) -> dict[str, int]:
    return {i.code: i.count for i in result.report.issues}


# ------------------------------------------------------------------------------------------ hierarchy and substation
def test_hierarchy_follows_the_regulators_areas(result: BdgdImportResult) -> None:
    h = result.hierarchy
    assert [(r.code, r.name) for r in h.regions] == [("DISTRIBUTOR_9999", "Distributor 9999")]
    assert {s.code: s.name for s in h.sub_regions} == {"CONJ-1": "EAST SIDE", "CONJ-2": "WEST SIDE"}
    stations = {s.code: s for s in h.substations}
    assert stations["RVS"].name == "RIVERSIDE" and stations["RVS"].sub_region_code == "CONJ-1"
    assert (stations["RVS"].voltage_primary_kv, stations["RVS"].voltage_secondary_kv) == (138.0, 13.8)
    assert stations["RVS"].capacity_mva == 20
    # No usable transformer: the area is the one it lies in; a bare number keeps its prefix.
    assert stations["LKE"].sub_region_code == "CONJ-2" and stations["LKE"].name == "SE 04"
    assert {f.code: (f.name, f.aliases, f.power_transformer_id) for f in h.feeders} == {
        RV01: ("Elm Grove", ("RV01",), "TR1_RVS"),
        RV02: ("Oak Park", ("RV02",), "TR1_RVS"),
    }
    assert not result.report.has_errors, result.report.to_text()


def test_the_grid_above_the_feeders(result: BdgdImportResult) -> None:
    g = result.grid
    (unit,) = g.power_transformers
    assert (unit.rated_mva, unit.forced_mva, unit.r_pct, unit.no_load_loss_kw) == (20, (25,), 0.5, 20.0)
    assert unit.attributes["x_pct_assumed"] is True
    (line,) = g.hv_lines
    assert line.substation_codes == ("LKE", "RVS") and line.nominal_kv == 138
    kinds = {e.id: (e.kind, e.nominal_kv) for e in g.substation_equipment}
    assert kinds == {
        "BAR_HV": ("busbar", 138.0),
        "BAR_MV": ("busbar", 13.8),
        "BAY_1": ("bay", None),
        "HV_KS": ("disconnector", 138.0),  # its voltage comes from the busbar it hangs on
    }
    towers = {s.id: s for s in g.structures if s.kind == "tower"}
    assert set(towers) == {"TW1", "TW2", "TW3"} and towers["TW1"].shape == "lattice"
    assert issues(result)["POWER_TRANSFORMER_WITHOUT_DATASHEET"] == 1


def test_source_holds_the_transformer_and_the_operating_voltage(result: BdgdImportResult) -> None:
    source = net(result, RV01).source
    assert source.frequency_hz == 60 and source.kvll == 13.8
    assert source.operating_kv_ln[0] == pytest.approx(13.8 * 1.02 / 3**0.5, abs=1e-4)
    assert source.impedance.x1 == pytest.approx(0.12 * 13.8**2 / 20 + 13.8**2 / 5000, abs=1e-4)
    assert source.impedance.x0 == pytest.approx(0.12 * 13.8**2 / 20, abs=1e-4)
    assert result.library.get(EquipmentType.SOURCE, source.equipment_id) is not None


# ------------------------------------------------------------------------------------------ medium voltage
def test_a_feeder_starts_at_the_busbar_with_its_breaker(result: BdgdImportResult) -> None:
    n = net(result, RV01)
    assert n.head_node_id == "RVS_BA113.8KV"  # the switches spell it like the 138 kV bus
    assert section(result, "RV01_CB").from_node == n.head_node_id
    assert section(result, "RV01_KS").from_node == section(result, "RV01_CB").to_node
    assert device(result, DeviceType.BREAKER, "RV01_CB").equipment_id == "13.8KV_BREAKER_1250A"


def test_two_identical_spans_are_conductors_in_parallel(result: BdgdImportResult) -> None:
    line = device(result, DeviceType.OVERHEAD_LINE, "L1")
    assert line.attributes["parallel_cables"] == 2 and line.attributes["parallel_ids"] == ["L1B"]
    assert line.equipment_id == "13.8KV_3P_AL_4/0AWG_BARE"
    assert device(result, DeviceType.CABLE, "L2").equipment_id == "13.8KV_3P_AL_185MM2_INSULATED"


def test_a_recloser_and_its_isolators_are_in_series(result: BdgdImportResult) -> None:
    on = {d.id: d.location for d in net(result, RV01).devices if d.section_id == "RC1"}
    assert on == {"RC1": DeviceLocation.BODY, "RC1_A": DeviceLocation.FROM, "RC1_B": DeviceLocation.TO}


def test_a_fuse_goes_in_front_of_the_transformer_it_is_named_after(result: BdgdImportResult) -> None:
    fuse = section(result, "T1_DP_7")
    assert section(result, "L4").from_node == fuse.to_node, "T1's lateral is behind the fuse"
    assert section(result, "L3").from_node == fuse.from_node, "the trunk is not"
    item = result.library.get(EquipmentType.FUSE, device(result, DeviceType.FUSE, "T1_DP_7").equipment_id)
    assert item is not None and (item.id, item.rated_current_a, item.params["fuse_type"]) == (
        "13.8KV_FUSE_6K",
        6,
        "K",
    )


def test_a_fuse_never_feeds_more_phases_than_it_has() -> None:
    rows = tables.layers()["UNSEMT"]
    next(r for r in rows if r["COD_ID"] == "T1_DP_7")["FAS_CON"] = "A"
    changed = import_bdgd(tables.source(UNSEMT=rows), ["RVS"])
    behind = section(changed, "T1_DP_7").to_node
    assert not [s for s in net(changed, RV01).sections if s.from_node == behind and s.phase is Phase.ABC]


def test_a_transformer_without_a_switch_record_gets_the_link_of_its_own_record(
    result: BdgdImportResult,
) -> None:
    fuse = device(result, DeviceType.FUSE, "T2")
    assert fuse.section_id == "T2_TR" and fuse.equipment_id == "13.8KV_FUSE_2H" and fuse.phase is Phase.B
    unit = result.library.get(
        EquipmentType.TRANSFORMER, device(result, DeviceType.TRANSFORMER, "T2").equipment_id
    )
    assert unit is not None and unit.id == "1P_7.967/0.44KV_10KVA" and unit.phases == 1


def test_an_element_that_closes_a_loop_ends_beside_the_trunk(result: BdgdImportResult) -> None:
    loop = section(result, "L6")
    assert "RVS_RV01_P5_P2" in (loop.from_node, loop.to_node)
    assert issues(result)["LOOP_SPLIT"] == 1
    own = next(n for n in net(result, RV01).nodes if n.id == "RVS_RV01_P5_P2")
    assert own.structure_id == "P5" and own.lonlat == tables.PLACES["P5"]


def test_an_open_switch_shares_a_node_with_the_other_feeder(result: BdgdImportResult) -> None:
    tie = device(result, DeviceType.SWITCH, "TIE1")
    assert tie.state is SwitchState.OPEN and tie.attributes["tie_to"] == RV02
    shared = section(result, "TIE1").to_node
    assert shared in {n.id for n in net(result, RV02).nodes}
    assert result.report.counts["ties_joined"] == 1


def test_elements_out_of_service_are_left_out(result: BdgdImportResult) -> None:
    assert "OLD" not in {s.id for s in net(result, RV01).sections}
    assert issues(result)["OUT_OF_SERVICE"] == 1


def test_a_capacitor_sits_on_the_section_that_feeds_its_node(result: BdgdImportResult) -> None:
    bank = device(result, DeviceType.SHUNT_CAPACITOR, "CAP1")
    assert section(result, bank.section_id).to_node == "RVS_RV01_P4" and bank.location is DeviceLocation.TO


# ------------------------------------------------------------------------------------------ loads
def test_loads_are_taken_at_the_feeders_peak(result: BdgdImportResult) -> None:
    peak = result.peaks[RV02]
    assert (peak.day_type, peak.time) == ("workday", "19:00")
    loads = net(result, RV02).loads
    # 200 kWh a month; per day type the curve is worth 27, 26 and 25 kWh for each kW of its base.
    days = {28: (20, 4, 4)}[28]  # February 2025, the shortest month, has the highest demand
    kw = 200 / (days[0] * 27 + days[1] * 26 + days[2] * 25) * 4
    assert peak.month == 2 and peak.kw == pytest.approx(2 * kw)
    assert {(ld.phase, ld.kva) for ld in loads} == {(p, round(kw / 0.92, 3)) for p in (Phase.A, Phase.B)}
    assert all(ld.customers == 1 and ld.energy_kwh_year == 2400 for ld in loads)


def test_phases_nobody_surveyed_are_spread(result: BdgdImportResult) -> None:
    """All of T1's single-phase customers are on A: that is a service type, not a phase."""
    loads = [ld for ld in net(result, RV01).loads if ld.device_id == "LD-T1"]
    assert {ld.phase for ld in loads} == {Phase.ABC}
    assert issues(result)["LOAD_PHASE_NOT_SURVEYED"] == 1
    # The low-voltage records keep what the source says.
    assert {ld.phase for ld in result.grid.lv_loads if ld.transformer_id == "T1"} == {Phase.A, Phase.AB}


def test_medium_voltage_customers_generation_and_lamps(result: BdgdImportResult) -> None:
    n = net(result, RV01)
    plant = next(ld for ld in n.loads if ld.device_id.startswith("MVC-"))
    assert plant.consumer_class == "INDUSTRIAL" and plant.energy_kwh_year == 60_000
    pv = device(result, DeviceType.PV, "PV-T1")
    assert pv.attributes["kw"] == 5 and pv.attributes["snapshot_irradiance"] == 0  # the peak is after sunset
    pole = next(s for s in result.grid.structures if s.id == "P7")
    assert pole.attributes["lamps"] == [{"type": "led", "watts": 100, "count": 1}]
    assert issues(result)["SUPPLY_POINT_NOT_CONNECTED"] == 1  # the customer of an unknown circuit


def test_low_voltage_network(result: BdgdImportResult) -> None:
    (span,) = result.grid.lv_segments
    assert (span.transformer_id, span.from_node, span.to_structure) == ("T1", "T1_P5", "P7")
    assert result.library.get(EquipmentType.OVERHEAD_LINE, span.equipment_id).rated_kv == 0.38
    at_pole = [
        ld for ld in result.grid.lv_loads if ld.structure_id == "P7" and ld.consumer_class == "RESIDENTIAL"
    ]
    assert sum(ld.customers for ld in at_pole) == 2 and sum(ld.generation_kw for ld in at_pole) == 5
    owners = {(p.owner_kind, p.owner) for p in result.grid.load_profiles}
    assert ("feeder", RV01) in owners and ("consumer_class", "RESIDENTIAL") in owners


def test_nothing_identifies_a_customer(result: BdgdImportResult) -> None:
    text = "".join(n.model_dump_json() for n in result.networks) + result.grid.model_dump_json()
    assert "secret-registration" not in text and "DROP1" not in text


def test_every_node_has_a_place(result: BdgdImportResult) -> None:
    assert all(n.lonlat for x in result.networks for n in x.nodes)
    assert next(s for s in result.grid.structures if s.id == "P1").height_m == 12


# ------------------------------------------------------------------------------------------ what uses the result
def test_cim_documents_are_consistent(result: BdgdImportResult) -> None:
    whole = grid_to_cim(result.hierarchy, result.grid, result.library)
    xml, report = feeder_to_rdf(whole)
    assert report.valid, report.problems
    assert {"Line", "Tower", "Pole", "VoltageLevel", "BusbarSection", "Bay", "PowerTransformer"} <= set(
        report.counts
    )
    feeder = result.hierarchy.feeder(RV01)
    own = feeder_to_cim(net(result, RV01), result.library, feeder)
    assert feeder_to_rdf(own, substation=("RVS", "RIVERSIDE"))[1].valid
    # The low-voltage side of T1 is one node in both documents.
    mrids = [{o.mrid for o in m.of_class("ConnectivityNode") if o.name == "T1_P5"} for m in (whole, own)]
    assert mrids[0] == mrids[1] and len(mrids[0]) == 1
    assert "zPosition" not in xml  # no elevation model was given


def test_structures_follow_the_cim_definitions(result: BdgdImportResult) -> None:
    """CIM: ``Pole.length`` includes the part in the ground, ``Structure.height`` is the visible height."""
    xml, report = feeder_to_rdf(grid_to_cim(result.hierarchy, result.grid, result.library))
    pole = xml.split("<cim:Pole ")[1].split("</cim:Pole>")[0]
    tower = xml.split("<cim:Tower ")[1].split("</cim:Tower>")[0]
    assert "<cim:Pole.length>" in pole and "Structure.height" not in pole
    assert "<cim:Structure.height>" in tower
    concrete = (
        'Structure.materialKind rdf:resource="http://iec.ch/TC57/CIM100#StructureMaterialKind.concrete"'
    )
    assert concrete in pole
    assert "Pole.ratedLoad" in report.extension_properties  # CIM has no attribute for the rated top load


def test_the_design_profile_learns_the_utilitys_practice(result: BdgdImportResult) -> None:
    practice = build_design_profile(result.networks, result.library)["practice"]
    assert (practice["voltage_kv"], practice["frequency_hz"]) == (13.8, 60)
    assert practice["construction"] == "overhead" and practice["dt_strategy"] == "three_phase"
    assert "fuse_ratio" not in practice, "one pair is no practice"


def test_an_unknown_substation_is_an_error() -> None:
    with pytest.raises(NotFoundError):
        import_bdgd(tables.source(), ["NOPE"])


@pytest.mark.parametrize(
    ("link", "amps"), [("6K", 6), ("05H", 0.5), ("65T", 65), ("LAM", None), ("", None), ("K", None)]
)
def test_fuse_links(link: str, amps: float | None) -> None:
    assert link_amps(link) == amps


def test_geometry_helpers() -> None:
    ring = [(0.0, 0.0), (2.0, 0.0), (2.0, 2.0), (0.0, 2.0)]
    assert centroid(ring) == (1.0, 1.0)
    assert inside((1, 1), ring) and not inside((3, 1), ring)
    assert distance_to_ring_m((1, 1), ring) == 0
    assert distance_to_ring_m((3, 1), ring) == pytest.approx(111_195, rel=0.001)


def test_the_backends_test_network_is_up_to_date() -> None:
    current = backend_fixture.TARGET.read_text(encoding="utf-8")
    assert current == backend_fixture.content(), "run: python tools/backend_fixture.py"
