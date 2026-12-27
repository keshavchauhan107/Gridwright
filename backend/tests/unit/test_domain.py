from __future__ import annotations

import pytest

from gridwright.domain.enums import DeviceLocation, DeviceType, EquipmentType, Phase
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.geometry import haversine_m, polyline_length_m
from gridwright.domain.hierarchy import Feeder, Hierarchy, Region, SubRegion, Substation
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section


class TestEnums:
    @pytest.mark.parametrize("code", [1, 2, 4, 5, 8, 10, 12, 13, 14, 17, 20])
    def test_device_type_round_trip(self, code: int) -> None:
        assert DeviceType.from_cyme(code).cyme_code == code

    def test_unknown_device_type(self) -> None:
        with pytest.raises(ValueError, match="Unsupported"):
            DeviceType.from_cyme(99)

    @pytest.mark.parametrize(
        ("code", "phase"),
        [
            (0, Phase.NONE),
            (1, Phase.A),
            (3, Phase.C),
            (4, Phase.AB),
            (5, Phase.AC),
            (6, Phase.BC),
            (7, Phase.ABC),
            (None, Phase.NONE),
        ],
    )
    def test_phase_codes(self, code: int | None, phase: Phase) -> None:
        assert Phase.from_cyme(code) is phase
        if code is not None:
            assert phase.cyme_code == code

    def test_phase_set_logic(self) -> None:
        assert Phase.A.issubset(Phase.ABC)
        assert not Phase.AB.issubset(Phase.AC)
        assert Phase.NONE.issubset(Phase.A)
        assert Phase.from_conductors({"C", "A"}) is Phase.AC
        assert Phase.ABC.size == 3

    def test_location_codes(self) -> None:
        assert DeviceLocation.from_cyme(1) is DeviceLocation.FROM
        assert DeviceLocation.from_cyme(2) is DeviceLocation.TO
        assert DeviceLocation.from_cyme(None) is DeviceLocation.BODY

    def test_device_classification(self) -> None:
        assert DeviceType.CABLE.is_conductor
        assert DeviceType.FUSE.is_protective
        assert DeviceType.SWITCH.is_switching and not DeviceType.SWITCH.is_protective
        assert EquipmentType.for_device(DeviceType.SPOT_LOAD) is None


class TestEquipment:
    def test_placeholders(self) -> None:
        assert Equipment(type=EquipmentType.BREAKER, id="DEFAULT").is_placeholder
        assert Equipment(type=EquipmentType.TRANSFORMER, id="3P_0/0_990KVA").is_placeholder
        assert not Equipment(type=EquipmentType.TRANSFORMER, id="3P_11/0.415KV_630KVA").is_placeholder

    def test_full_load_current(self) -> None:
        dt1 = Equipment(
            type=EquipmentType.TRANSFORMER, id="x", phases=1, rated_kva=25, params={"primary_kv": 6.35}
        )
        dt3 = Equipment(
            type=EquipmentType.TRANSFORMER, id="y", phases=3, rated_kva=630, params={"primary_kv": 11.0}
        )
        assert dt1.primary_full_load_current_a() == pytest.approx(3.937, rel=1e-3)
        assert dt3.primary_full_load_current_a() == pytest.approx(33.07, rel=1e-3)

    def test_library_index(self) -> None:
        lib = EquipmentLibrary(items=[Equipment(type=EquipmentType.FUSE, id="F10", rated_current_a=10)])
        assert lib.get(EquipmentType.FUSE, "F10") is not None
        lib.add(Equipment(type=EquipmentType.FUSE, id="F10", rated_current_a=12))
        assert len(lib) == 1
        assert lib.get(EquipmentType.FUSE, "F10").rated_current_a == 12  # type: ignore[union-attr]
        assert (EquipmentType.FUSE, "F10") in lib


class TestGeometry:
    def test_haversine(self) -> None:
        # One degree of latitude is about 111.2 km.
        assert haversine_m((77.0, 28.0), (77.0, 29.0)) == pytest.approx(111_195, rel=1e-3)
        assert polyline_length_m([(77.0, 28.0), (77.0, 28.5), (77.0, 29.0)]) == pytest.approx(
            111_195, rel=1e-3
        )


class TestHierarchy:
    def test_integrity(self) -> None:
        h = Hierarchy(
            regions=[Region(code="C1", name="Region")],
            sub_regions=[
                SubRegion(code="D1", name="Div", region_code="C1"),
                SubRegion(code="SD1", name="Sub", region_code="DX"),
            ],
            substations=[Substation(code="SS1", name="Grid", sub_region_code="SD1")],
            feeders=[
                Feeder(code="F1", name="F", substation_code="SS1"),
                Feeder(code="F1", name="dup", substation_code="SS9"),
            ],
        )
        errors = h.integrity_errors()
        assert "duplicate feeder code 'F1'" in errors
        assert any("unknown region 'DX'" in e for e in errors)
        assert any("unknown substation 'SS9'" in e for e in errors)
        assert len(h.feeders_of("SS1")) == 1


class TestNetwork:
    def _net(self) -> FeederNetwork:
        return FeederNetwork(
            feeder_code="F1",
            head_node_id="A",
            nodes=[Node(id="A"), Node(id="B"), Node(id="C")],
            sections=[
                Section(id="S1", from_node="A", to_node="B"),
                Section(id="S2", from_node="B", to_node="C"),
            ],
            devices=[
                Device(id="1", type=DeviceType.CABLE, section_id="S1", length_m=10),
                Device(id="1", type=DeviceType.FUSE, section_id="S2", location=DeviceLocation.FROM),
                Device(id="L", type=DeviceType.SPOT_LOAD, section_id="S2"),
            ],
            loads=[CustomerLoad(device_id="L", customer_id="c", kva=5)],
        )

    def test_no_reference_errors(self) -> None:
        assert self._net().reference_errors() == []

    def test_reference_errors(self) -> None:
        net = self._net()
        net.sections.append(Section(id="S3", from_node="C", to_node="Z"))
        net.devices.append(Device(id="9", type=DeviceType.SWITCH, section_id="NOPE"))
        net.loads.append(CustomerLoad(device_id="missing", customer_id="x", kva=1))
        errors = net.reference_errors()
        assert any("'Z' does not exist" in e for e in errors)
        assert any("unknown section 'NOPE'" in e for e in errors)
        assert any("unknown spot load 'missing'" in e for e in errors)

    def test_summary(self) -> None:
        s = self._net().summary()
        assert s["sections"] == 2
        assert s["conductor_length_m"] == 10
        assert s["connected_load_kva"] == 5
        assert s["devices"] == {"cable": 1, "fuse": 1, "spot_load": 1}
