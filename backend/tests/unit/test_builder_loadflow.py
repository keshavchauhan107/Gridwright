from __future__ import annotations

import cmath
import math

import pytest

from gridwright.analysis.loadflow import run_load_flow
from gridwright.core.errors import ValidationFailedError
from gridwright.design.builder import next_feeder_code
from gridwright.domain.enums import DeviceType, EquipmentType, NetworkMode, Phase, SwitchState
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.geometry import haversine_m
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section, Source
from gridwright.geo.polyline import Polyline, bearing, offset
from tests.conftest import build


class TestBuilder:
    def test_hvds_structure(self, library: EquipmentLibrary) -> None:
        r = build(library, dt_count=9, rmu_count=2)
        net = r.network
        assert net.reference_errors() == []
        assert len(net.devices_of_type(DeviceType.TRANSFORMER)) == 9
        assert len(net.devices_of_type(DeviceType.FUSE)) == 9
        assert len(net.devices_of_type(DeviceType.SWITCH)) == 4  # 2 RMUs x (ring-in, ring-out)
        tap_phases = [
            s.phase
            for s in net.sections
            if s.phase.size == 1
            and net.devices_on(s.id)
            and any(d.type is DeviceType.TRANSFORMER for d in net.devices_on(s.id))
        ]
        assert tap_phases.count(Phase.A) == tap_phases.count(Phase.B) == tap_phases.count(Phase.C) == 3
        assert net.source is not None and net.source.equipment_id == "RIVERSIDE GRID_11KV"
        assert r.feeder.name == "TEST FEEDER"
        assert r.bill_of_quantities["items"]["transformer:1P_6.35/0.24KV_25KVA"] == 9
        assert r.bill_of_quantities["connected_kva"] == pytest.approx(9 * 12.5)

    def test_geo_trunk_follows_route(self, library: EquipmentLibrary) -> None:
        route = [(77.2555, 28.7123), (77.2600, 28.7123), (77.2600, 28.7170)]
        r = build(library, route=route, dt_count=4, rmu_count=1)
        trunk = [
            d
            for d in r.network.devices
            if d.type is DeviceType.CABLE and d.equipment_id == "11KV_3P_300_AL_XLPE"
        ]
        total = sum(d.length_m or 0 for d in trunk)
        assert total == pytest.approx(Polyline(route).length_m, rel=0.01)
        coords = [n.lonlat for n in r.network.nodes if n.lonlat]
        assert all(77.25 < lon < 77.27 and 28.71 < lat < 28.72 for lon, lat in coords)
        assert any(s.vertices for s in r.network.sections)  # the corner is kept as a vertex

    def test_schematic_has_no_coordinates(self, library: EquipmentLibrary) -> None:
        r = build(library, mode="schematic")
        assert all(n.lonlat is None for n in r.network.nodes)
        assert r.feeder.mode is NetworkMode.SCHEMATIC

    def test_three_phase_strategy(self, library: EquipmentLibrary) -> None:
        r = build(library, dt_strategy="three_phase", dt_count=4, dt_kva=500, rmu_count=2)
        dts = r.network.devices_of_type(DeviceType.TRANSFORMER)
        assert {d.equipment_id for d in dts} == {"3P_11/0.415KV_630KVA"}  # smallest >= 500 kVA
        assert len(r.network.devices_of_type(DeviceType.BREAKER)) >= 1

    def test_tie_is_normally_open(self, library: EquipmentLibrary) -> None:
        r = build(
            library, tie={"to_feeder": "HLTP-11KV-000002", "to_node": "NT", "to_lonlat": (77.26, 28.72)}
        )
        tie = [d for d in r.network.devices if d.state is SwitchState.OPEN]
        assert len(tie) == 1
        node = next(n for n in r.network.nodes if n.id == "NT")
        assert node.lonlat == (77.26, 28.72)

    def test_bad_equipment(self, library: EquipmentLibrary) -> None:
        with pytest.raises(ValidationFailedError, match="not in the library"):
            build(library, trunk_equipment="NOPE")

    def test_feeder_codes(self) -> None:
        assert next_feeder_code("RVSD", {"RVSD-11KV-013272", "RVSD-11KV-029177"}) == "RVSD-11KV-029178"
        assert next_feeder_code("NEW", set()) == "NEW-11KV-900001"


class TestPolyline:
    def test_offset_and_bearing(self) -> None:
        p = offset((77.0, 28.0), 90, 100)
        assert haversine_m((77.0, 28.0), p) == pytest.approx(100, rel=5e-3)
        assert bearing((77.0, 28.0), p) == pytest.approx(90, abs=0.1)

    def test_interpolation(self) -> None:
        line = Polyline([(77.0, 28.0), (77.01, 28.0)])
        mid = line.point_at(line.length_m / 2)
        assert mid[0] == pytest.approx(77.005, abs=1e-6)
        assert line.vertices_between(0, line.length_m) == []
        with pytest.raises(ValueError, match="two points"):
            Polyline([(0.0, 0.0)])


class TestLoadFlow:
    def _single(
        self, kva: float, pf: float = 100.0, length_m: float = 1000.0
    ) -> tuple[FeederNetwork, EquipmentLibrary]:
        lib = EquipmentLibrary(
            items=[
                Equipment(
                    type=EquipmentType.CABLE,
                    id="C",
                    rated_kv=11,
                    phases=3,
                    rated_current_a=300,
                    params={"r1_ohm_per_km": 0.1, "x1_ohm_per_km": 0.1},
                )
            ]
        )
        net = FeederNetwork(
            feeder_code="F",
            head_node_id="A",
            source=Source(id="S", node_id="A", kvll=11.0),
            nodes=[Node(id="A"), Node(id="B"), Node(id="L")],
            sections=[
                Section(id="S1", from_node="A", to_node="B"),
                Section(id="S2", from_node="B", to_node="L"),
            ],
            devices=[
                Device(id="S1", type=DeviceType.CABLE, section_id="S1", equipment_id="C", length_m=length_m),
                Device(id="LD", type=DeviceType.SPOT_LOAD, section_id="S2"),
            ],
            loads=[CustomerLoad(device_id="LD", customer_id="c", kva=kva, power_factor_pct=pf)],
        )
        return net, lib

    def test_matches_hand_calculation(self) -> None:
        net, lib = self._single(3000)
        lf = run_load_flow(net, lib)
        assert lf.converged
        v = 11000 / math.sqrt(3)
        z = complex(0.1, 0.1)
        i = 1_000_000 / v  # 1 MW per phase at unity PF, first estimate
        expected = abs(cmath.rect(v, 0) - z * i) / v
        assert lf.voltage_pu["B"]["A"] == pytest.approx(expected, abs=2e-5)
        assert lf.section_current_a("S1") == pytest.approx(
            3000 / (math.sqrt(3) * 11) / lf.voltage_pu["B"]["A"], rel=1e-3
        )
        assert lf.losses_kw == pytest.approx(3 * lf.section_current_a("S1") ** 2 * 0.1 / 1000, rel=1e-3)
        assert lf.summary()["load_kw"] == pytest.approx(3000)

    def test_single_phase_load_only_on_its_phase(self) -> None:
        net, lib = self._single(100)
        net.loads[0] = net.loads[0].model_copy(update={"phase": Phase.A})
        net.sections[1] = net.sections[1].model_copy(update={"phase": Phase.B})
        lf = run_load_flow(net, lib)
        assert set(lf.voltage_pu["L"]) == {"B"}
        assert lf.current_a["S1"]["A"] == pytest.approx(0)
        assert lf.current_a["S1"]["B"] > 0

    def test_generated_feeder(self, library: EquipmentLibrary) -> None:
        r = build(library, dt_count=30, target_load_kva=1500, mode="schematic", trunk_length_m=5000)
        lf = run_load_flow(r.network, library)
        s = lf.summary()
        assert s["converged"] and 0 < s["max_voltage_drop_pct"] < 5
        assert s["load_kw"] == pytest.approx(1500 * 0.98, rel=1e-3)


def test_feeder_code_prefix_is_short_and_clean(library: EquipmentLibrary) -> None:
    from gridwright.design.builder import build_feeder
    from gridwright.design.spec import FeederDesignSpec
    from tests.conftest import STATION

    station = STATION.model_copy(update={"code": "LINDEN_FAIRVIEW_SS"})
    result = build_feeder(
        FeederDesignSpec(substation_code=station.code, name="x", dt_count=2), library, station
    )
    assert result.feeder.code == "LINDEN-11KV-900001"
