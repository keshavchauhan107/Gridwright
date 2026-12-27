"""Hierarchy conversion from older files, and the grid model (gridwright.domain.grid) in stores and files."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from gridwright.core.errors import NotFoundError
from gridwright.domain.enums import Phase
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.grid import (
    GridModel,
    HvLine,
    HvSegment,
    LoadProfile,
    LvLoad,
    LvSegment,
    PowerTransformer,
    Structure,
    SubstationEquipment,
    merge_grids,
)
from gridwright.domain.hierarchy import Feeder, Hierarchy, Region, SubRegion, Substation
from gridwright.formats.nahb import NahbDocument, nahb_bytes, read_nahb
from gridwright.store.memory import MemoryStore

FEEDER = "RVS-13.8KV-000001"


def hierarchy() -> Hierarchy:
    return Hierarchy(
        regions=[Region(code="NORTH", name="North")],
        sub_regions=[SubRegion(code="NORTH-1", name="North 1", region_code="NORTH")],
        substations=[Substation(code="RVS", name="Riverside", sub_region_code="NORTH-1")],
        feeders=[Feeder(code=FEEDER, name="F1", substation_code="RVS", power_transformer_id="T1")],
    )


def grid() -> GridModel:
    a, b, c = (-48.0, -15.8), (-48.001, -15.8), (-48.002, -15.8)
    return GridModel(
        structures=[
            Structure(id="P1", lonlat=a, ground_elevation_m=1100.5, height_m=11, material="concrete"),
            Structure(id="P2", lonlat=b, height_m=9),
            Structure(id="TW1", kind="tower", lonlat=c, height_m=28),
            Structure(id="UNUSED", lonlat=c),
        ],
        power_transformers=[
            PowerTransformer(id="T1", substation_code="RVS", primary_kv=138, secondary_kv=13.8, rated_mva=20,
                             forced_mva=(26, 32), lonlat=a)
        ],
        substation_equipment=[
            SubstationEquipment(id="BB1", substation_code="RVS", kind="busbar", nominal_kv=13.8, from_node="BUS")
        ],
        hv_lines=[HvLine(id="L1", name="NORTH-RVS", nominal_kv=138, substation_codes=("RVS",))],
        hv_segments=[
            HvSegment(id="H1", line_id="L1", from_node="h1", to_node="h2", from_structure="TW1", length_m=100,
                      path=[c, a])
        ],
        lv_segments=[
            LvSegment(id="S1", feeder_code=FEEDER, transformer_id="DT1", from_node="n1", to_node="n2",
                      from_structure="P1", to_structure="P2", length_m=30, path=[a, b])
        ],
        lv_loads=[
            LvLoad(feeder_code=FEEDER, transformer_id="DT1", node="n2", consumer_class="RESIDENTIAL",
                   phase=Phase.A, customers=7, energy_kwh_year=9000, kva=4.2, structure_id="P2")
        ],
        load_profiles=[
            LoadProfile(owner_kind="consumer_class", owner="RESIDENTIAL", day_type="workday", values=[0.5] * 96),
            LoadProfile(owner_kind="feeder", owner=FEEDER, day_type="workday", values=[1.0] * 24),
        ],
    )  # fmt: skip


def test_old_hierarchy_is_converted() -> None:
    old = {
        "circles": [{"code": "C", "name": "C"}],
        "divisions": [{"code": "D", "name": "D", "circle_code": "C"}],
        "sub_divisions": [{"code": "SD", "name": "SD", "division_code": "D"}],
        "substations": [{"code": "S", "name": "S", "sub_division_code": "SD"}],
        "feeders": [],
    }
    h = Hierarchy.model_validate(old)
    assert [r.code for r in h.regions] == ["C"]
    assert h.sub_regions[0].region_code == "C"
    assert h.substations[0].sub_region_code == "D"
    assert h.integrity_errors() == []
    assert "circles" in old  # the input is not changed


def test_parts_carry_their_structures() -> None:
    g = grid()
    assert g.reference_errors() == []
    assert {s.id for s in g.for_feeder(FEEDER).structures} == {"P1", "P2"}
    assert {s.id for s in g.for_feeder(FEEDER, ["UNUSED"]).structures} == {"P1", "P2", "UNUSED"}
    station = g.for_substation("RVS")
    assert {s.id for s in station.structures} == {"TW1"} and station.hv_segments and not station.lv_segments
    assert g.for_substation("OTHER").is_empty
    assert not g.upper().structures and g.upper().power_transformers


def test_what_stands_around_feeders() -> None:
    g = grid()

    def around(lon: float | None, structure: str | None = None) -> GridModel:
        at = None if lon is None else (lon, -15.8)
        return g.around({FEEDER: [(at, structure), (None, None)]}, {"RVS"})

    here = around(-48.001, "UNUSED")
    assert {s.id for s in here.structures} == {"P1", "P2", "TW1", "UNUSED"}
    assert here.reference_errors() == [] and here.lv_segments and here.hv_segments and here.hv_lines
    assert here.power_transformers and here.substation_equipment
    assert not here.lv_loads and not here.load_profiles
    # The high-voltage line is some 200 m away at most; the low voltage belongs to the feeder wherever it is
    for elsewhere in (around(-48.1), around(None)):
        assert not elsewhere.hv_segments and not elsewhere.hv_lines
        assert {s.id for s in elsewhere.structures} == {"P1", "P2"}
    assert g.around({"OTHER": []}, set()).is_empty


def test_reference_errors_and_merge() -> None:
    g = grid()
    broken = g.model_copy(update={"structures": g.structures[1:], "hv_lines": []})
    errors = " ".join(broken.reference_errors())
    assert "'P1' is referenced" in errors and "unknown line 'L1'" in errors
    assert merge_grids([g, g]).counts() == g.counts()


def test_hourly_profile() -> None:
    profile = LoadProfile(owner_kind="feeder", owner="F", day_type="sunday", values=[0, 1, 0, 1] * 24)
    assert profile.hourly() == [0.5] * 24


async def test_the_same_file_has_the_same_revision(tmp_path: Path) -> None:
    file = tmp_path / "workspace.nahb"
    file.write_bytes(nahb_bytes(NahbDocument(hierarchy=hierarchy(), grid=grid())))
    first, second = MemoryStore(file), MemoryStore(file)
    assert await first.revision() == await second.revision()
    await second.save_equipment(EquipmentLibrary())
    assert await first.revision() != await second.revision()


async def test_file_round_trip_and_memory_store() -> None:
    from gridwright.domain.network import FeederNetwork

    net = FeederNetwork(feeder_code=FEEDER, head_node_id="")
    doc = NahbDocument(hierarchy=hierarchy(), networks=[net], grid=grid())
    back = read_nahb(io.BytesIO(nahb_bytes(doc)))
    assert back.grid == grid() and back.hierarchy == hierarchy()
    store = MemoryStore(document=back)
    assert len((await store.grid(feeder=FEEDER)).lv_segments) == 1
    revision = await store.revision()
    networks, around = await store.surroundings([FEEDER])
    assert [n.feeder_code for n in networks] == [FEEDER]
    assert around.lv_segments and around.power_transformers and not around.hv_segments  # no node has a place
    with pytest.raises(NotFoundError):
        await store.surroundings([FEEDER, "NO-SUCH"])
    assert await store.revision() == revision
    await store.save_grid(grid())  # same keys: replaced, not doubled
    assert await store.revision() != revision
    assert (await store.full_grid()).counts() == grid().counts()
    await store.delete_entity(Feeder, FEEDER)
    assert not (await store.full_grid()).lv_segments
