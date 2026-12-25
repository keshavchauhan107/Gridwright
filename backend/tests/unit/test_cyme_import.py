from __future__ import annotations

import pytest

from gridwright.domain.enums import DeviceLocation, DeviceType, EquipmentType, Phase, SwitchState
from gridwright.domain.hierarchy import UNASSIGNED
from gridwright.importers.cyme import CymeImportResult, InMemorySource
from gridwright.importers.cyme.equipment import import_equipment
from gridwright.importers.cyme.report import ImportReport
from tests.fixtures.cyme_tables import EQUIPMENT_TABLES


class TestEquipmentImport:
    def test_catalogues_and_ratings(self) -> None:
        report = ImportReport(source="test")
        lib = import_equipment(InMemorySource(EQUIPMENT_TABLES), report)
        cable = lib.get(EquipmentType.CABLE, "11KV_3P_300_AL_XLPE")
        tap = lib.get(EquipmentType.CABLE, "6.35KV_1P_1C X 95 SQ.MM")
        dt1 = lib.get(EquipmentType.TRANSFORMER, "1P_6.35/0.24KV_25KVA")
        busbar = lib.get(EquipmentType.OVERHEAD_LINE, "11KV_BUSBAR_AL")
        assert cable is not None and tap is not None and dt1 is not None and busbar is not None
        assert (cable.phases, cable.rated_kv, cable.rated_current_a) == (3, 11.0, 354.0)
        assert cable.params["r1_ohm_per_km"] == 0.1
        assert (tap.phases, tap.rated_kv) == (1, 6.35)
        assert (dt1.phases, dt1.rated_kva, dt1.params["primary_kv"]) == (1, 25.0, 6.35)
        assert busbar.rated_kv == 11.0 and busbar.phases == 3
        assert lib.get(EquipmentType.BREAKER, "11KV_3P_1250A").params["interrupting_ka"] == 25.0  # type: ignore[union-attr]
        assert report.counts["equipment.transformer"] == 3
        skipped = report.issue("EQUIPMENT_TABLE_NOT_IMPORTED")
        assert skipped is not None and skipped.samples == ["CYMEQWINDMODEL"]

    def test_rows_without_id_are_reported(self) -> None:
        report = ImportReport(source="test")
        lib = import_equipment(
            InMemorySource({"CYMEQFUSE": [{"EquipmentId": " ", "RatedCurrent": 5}]}), report
        )
        assert len(lib) == 0
        assert report.issue("EQUIPMENT_WITHOUT_ID") is not None


class TestNetworkImport:
    def test_hierarchy(self, cyme_result: CymeImportResult) -> None:
        h = cyme_result.hierarchy
        assert h.integrity_errors() == []
        assert [c.code for c in h.circles] == [UNASSIGNED]
        assert [d.code for d in h.divisions] == ["HILLTOP"]
        assert {s.code for s in h.substations} == {"RVSD", "HLTP"}
        hltp = h.substation("HLTP")
        assert hltp is not None and hltp.name == "HILLTOP GRID"
        rvsd = h.substation("RVSD")
        assert rvsd is not None and rvsd.location is not None
        assert rvsd.source_equipment_ids == ("RIVERSIDE GRID_11KV",)
        f1 = h.feeder("RVSD-11KV-000001")
        assert f1 is not None and f1.name == "FEEDER ONE" and f1.aliases == ("RVSD-11KV-000001 - FEEDER ONE",)
        assert h.feeder("HLTP-11KV-000002") is not None
        assert cyme_result.feeder_source_ids["HLTP-11KV-000002"] == "HLTP-11KV-000002_ALPHA"

    def test_feeder_content(self, cyme_result: CymeImportResult) -> None:
        net = next(n for n in cyme_result.networks if n.feeder_code == "RVSD-11KV-000001")
        assert net.reference_errors() == []
        assert net.head_node_id == "N0"
        assert {n.id for n in net.nodes} == {"N0", "N1", "N2", "N3", "N4", "NT"}  # shared node attached
        s1 = next(s for s in net.sections if s.id == "S1")
        assert len(s1.vertices) == 2
        assert s1.vertices[0][0] < s1.vertices[1][0]  # ordered by PointIndex (west to east)
        s3 = next(s for s in net.sections if s.id == "S3")
        assert s3.phase is Phase.A

        devices = {d.uid: d for d in net.devices}
        assert devices["cable:S1"].length_m == 120.5
        assert devices["cable:S1"].attributes == {"parallel_cables": 1}
        assert devices["breaker:CB-1"].location is DeviceLocation.FROM
        assert devices["switch:SW-5"].state is SwitchState.OPEN
        assert (
            devices["switch:SW-2"].state is SwitchState.CLOSED and devices["switch:SW-2"].phase is Phase.ABC
        )
        assert devices["transformer:DT-3"].label == "TRF-1:SCHOOL"
        assert devices["transformer:DT-3"].location is DeviceLocation.TO
        assert net.summary()["open_points"] == 1

        assert net.source is not None
        assert net.source.kvll == 11.0 and net.source.impedance is not None
        assert net.source.operating_kv_ln == pytest.approx((6.350853,) * 3)

    def test_loads(self, cyme_result: CymeImportResult) -> None:
        net = next(n for n in cyme_result.networks if n.feeder_code == "RVSD-11KV-000001")
        loads = {ld.customer_id: ld for ld in net.loads}
        assert loads["C-1"].kva == 12.5 and loads["C-1"].power_factor_pct == 98.0
        assert loads["C-2"].kva == 9.0 and loads["C-2"].power_factor_pct == 90.0  # PF defaulted
        assert cyme_result.network_report.issue("LOAD_PF_DEFAULTED") is not None

    def test_report(self, cyme_result: CymeImportResult) -> None:
        report = cyme_result.network_report
        codes = {i.code for i in report.issues}
        assert {
            "SHARED_NODE",
            "SUBSTATION_ALIAS_MERGED",
            "VOLTAGE_LABEL_VARIANTS",
            "PLACEHOLDER_EQUIPMENT",
            "DEVICE_TYPE_UNSUPPORTED",
            "NODE_WITHOUT_COORDINATES",
            "ADMIN_PLACEHOLDER_ID",
            "CIRCLE_SUBDIVISION_UNASSIGNED",
        } <= codes
        assert "REFERENCE_ERROR" not in codes
        assert "EQUIPMENT_NOT_IN_LIBRARY" not in codes
        assert report.counts["feeders"] == 2
        assert report.counts["devices.cable"] == 4
        assert not report.has_errors
        assert "Import report" in report.to_text()

    def test_unknown_equipment_is_an_error(self, cyme_result: CymeImportResult) -> None:
        from gridwright.importers.cyme import import_cyme_sources
        from tests.fixtures.cyme_tables import NETWORK_TABLES

        result = import_cyme_sources(InMemorySource({}), InMemorySource(NETWORK_TABLES))
        issue = result.network_report.issue("EQUIPMENT_NOT_IN_LIBRARY")
        assert issue is not None and result.network_report.has_errors

    def test_admin_node_without_coordinates(self, cyme_result: CymeImportResult) -> None:
        net = next(n for n in cyme_result.networks if n.feeder_code == "HLTP-11KV-000002")
        admin = next(n for n in net.nodes if n.id == "AAA1ADMINISTRATOR")
        assert admin.lonlat is None
        assert all(d.type is not DeviceType.SPOT_LOAD for d in net.devices)
