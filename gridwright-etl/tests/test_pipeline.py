"""The steps every source shares, and what a new source has to bring."""

from __future__ import annotations

import csv
from collections.abc import Sequence
from pathlib import Path
from typing import Any, ClassVar

import pytest
from gridwright.core.errors import NotFoundError, SourceDataError
from gridwright.domain.enums import DeviceType, EquipmentType, NetworkMode, Phase
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.hierarchy import Feeder, Hierarchy, Region, SubRegion, Substation
from gridwright.domain.network import Device, FeederNetwork, Node, Section, Source
from gridwright.formats.nahb import NahbDocument
from gridwright.importers.report import ImportReport

from gridwright_etl import sources
from gridwright_etl.check import check_consistency, check_rules, coverage
from gridwright_etl.model import Extract, Station
from gridwright_etl.naming import feeder_code, free_code, slug
from gridwright_etl.pipeline import add_elevation, extract
from gridwright_etl.selection import keep_substations, rename_region
from gridwright_etl.sources import adapter_for

RV01, RV02 = "RVS-13.8KV-000001", "RVS-13.8KV-000002"


class SpansAdapter:
    """A made-up source, as small as an adapter can be: ``spans.csv`` with one line per span of one feeder.

    ``docs/adding-a-source.md`` explains it step by step.
    """

    name: ClassVar[str] = "spans"
    title: ClassVar[str] = "Line spans in a CSV file"

    def recognises(self, path: Path) -> bool:
        return path.name == "spans.csv"

    def stations(self, path: Path) -> list[Station]:
        return [Station("HLT", "Hilltop", feeders=1)]

    def read(self, path: Path, substations: Sequence[str]) -> Extract:
        report = ImportReport(source=path.name)
        code = feeder_code("HLT", 11, "F7")
        wire = Equipment(
            type=EquipmentType.OVERHEAD_LINE, id="11KV_AL_95", params={"r1_ohm_per_km": 0.32, "x1_ohm_per_km": 0.35}
        )  # fmt: skip
        nodes: dict[str, Node] = {}
        sections, devices = [], []
        with path.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                for end in ("from", "to"):
                    place = (
                        (float(row[f"{end}_lon"]), float(row[f"{end}_lat"])) if row[f"{end}_lon"] else None
                    )
                    nodes[row[end]] = Node(id=row[end], lonlat=place)
                sections.append(
                    Section(id=row["id"], from_node=row["from"], to_node=row["to"], phase=Phase.ABC)
                )
                devices.append(
                    Device(
                        id=row["id"], type=DeviceType.OVERHEAD_LINE, section_id=row["id"], equipment_id=wire.id,
                        length_m=float(row["length_m"]),
                    )
                )  # fmt: skip
        network = FeederNetwork(
            feeder_code=code, head_node_id="A", nodes=list(nodes.values()), sections=sections, devices=devices,
            source=Source(id=f"{code}:SOURCE", node_id="A", kvll=11),
        )  # fmt: skip
        hierarchy = Hierarchy(
            regions=[Region(code="MADE_UP", name="Made up")],
            sub_regions=[SubRegion(code="NORTH", name="North", region_code="MADE_UP")],
            substations=[Substation(code="HLT", name="Hilltop", sub_region_code="NORTH")],
            feeders=[
                Feeder(code=code, name="F7", substation_code="HLT", voltage_kv=11, mode=NetworkMode.GEO)
            ],
        )
        report.counts = {"feeders": 1, "sections": len(sections)}
        return Extract(
            NahbDocument(hierarchy=hierarchy, networks=[network], equipment=EquipmentLibrary(items=[wire])),
            report,
        )


@pytest.fixture
def spans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(sources, "ADAPTERS", [*sources.ADAPTERS, SpansAdapter()])
    path = tmp_path / "spans.csv"
    path.write_text(
        "id,from,to,from_lon,from_lat,to_lon,to_lat,length_m\n"
        "S1,A,B,10,1,10.001,1,111\nS2,B,C,10.001,1,,,80\n",
        encoding="utf-8",
    )
    return path


def test_a_new_source_needs_only_an_adapter(spans: Path) -> None:
    result = extract(spans, region_name="Hill Power Ltd.")
    assert not result.report.has_errors, result.report.to_text()
    issue = result.report.issue("NODE_WITHOUT_POSITION")
    assert issue is not None and issue.samples == ["HLT-11KV-000007: C"]
    h = result.document.hierarchy
    assert h.regions[0].code == "HILL_POWER_LTD" and h.sub_regions[0].region_code == "HILL_POWER_LTD"
    covered = {c.data: (c.present, c.total) for c in coverage(result.document)}
    assert covered["Line impedance"] == (2, 2) and covered["Node with position"] == (2, 3)
    assert covered["Feeder with load"] == (0, 1)
    assert check_rules(result.document).feeders == 1


@pytest.mark.parametrize(
    ("name", "expected"),
    [("Utility.gdb", "bdgd"), ("Utility_2025.GDB.ZIP", "bdgd"), ("combined.csv", "cim"), ("a.nahb", "nahb")],
)
def test_the_source_is_found_from_the_path(tmp_path: Path, name: str, expected: str) -> None:
    assert adapter_for(tmp_path / name).name == expected


def test_a_folder_is_known_by_its_files(tmp_path: Path) -> None:
    (tmp_path / "EQP.mdb").touch()
    assert adapter_for(tmp_path).name == "cyme"
    assert adapter_for(tmp_path, "bdgd").name == "bdgd"  # the user knows better
    with pytest.raises(SourceDataError, match="Known: bdgd, cyme, cim, nahb"):
        adapter_for(tmp_path / "network.xyz")
    with pytest.raises(SourceDataError, match="no source 'shapefile'"):
        adapter_for(tmp_path, "shapefile")


def test_a_whole_distributor_is_never_read_by_accident(tmp_path: Path) -> None:
    with pytest.raises(SourceDataError, match="name the substations"):
        extract(tmp_path / "Utility.gdb")


def test_references_that_lead_nowhere_are_errors(document: NahbDocument) -> None:
    report = ImportReport(source="test")
    check_consistency(document, report)
    assert not report.issues
    document.networks[0].sections[0].from_node = "NOWHERE"
    document.networks[1].feeder_code = "UNKNOWN"
    check_consistency(document, report)
    issue = report.issue("INTEGRITY")
    assert report.has_errors and issue is not None and issue.count >= 2


def test_coverage_says_what_studies_and_3d_will_find(document: NahbDocument) -> None:
    covered = {c.data: c for c in coverage(document)}
    assert covered["Transformer datasheet"].percent == 100
    assert covered["Feeder with source impedance"].present == 2
    assert covered["Ground elevation"].present == 0 and covered["Ground elevation"].total > 0
    assert covered["Structure height"].present > 0


def test_only_the_chosen_substations_are_kept(document: NahbDocument) -> None:
    assert keep_substations(document, []) is document
    part = keep_substations(document, ["RVS"])
    assert [s.code for s in part.hierarchy.substations] == ["RVS"]
    assert {n.feeder_code for n in part.networks} == {RV01, RV02}
    assert len(part.grid.lv_segments) == len(document.grid.lv_segments)
    check_consistency(part, report := ImportReport(source="test"))
    assert not report.has_errors, report.to_text()
    other = keep_substations(document, ["LKE"])
    assert not other.networks and not other.grid.lv_segments
    with pytest.raises(NotFoundError, match="NOPE"):
        keep_substations(document, ["RVS", "NOPE"])


def test_a_region_is_renamed_only_when_there_is_one(document: NahbDocument) -> None:
    rename_region(document, "Vale Energía")
    assert document.hierarchy.regions[0].code == "VALE_ENERGIA"
    assert not document.hierarchy.integrity_errors()
    document.hierarchy.regions.append(Region(code="B", name="B"))
    with pytest.raises(SourceDataError, match="has 2"):
        rename_region(document, "Any")


def test_elevation_fills_only_what_the_source_left_open(document: NahbDocument) -> None:
    class Hill:
        def at(self, _lon: float, lat: float) -> float | None:
            return 1200.0

    first, *rest = document.grid.structures
    first.ground_elevation_m = 7.0
    hill: Any = Hill()
    assert add_elevation(Extract(document, ImportReport(source="test")), hill) == len(rest)
    assert first.ground_elevation_m == 7 and {s.ground_elevation_m for s in rest} == {1200}


def test_codes() -> None:
    assert feeder_code("RVS", 13.8, "RV12") == "RVS-13.8KV-000012"
    assert feeder_code("A-B", 34.5, "X") == "AB-34.5KV-000000"
    assert free_code("RVS-13.8KV-000001", ["RVS-13.8KV-000001"]) == "RVS-13.8KV-900001"
    assert slug("Neighbour Energía S.A.") == "NEIGHBOUR_ENERGIA_S_A"
