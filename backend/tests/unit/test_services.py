from __future__ import annotations

from pathlib import Path

import pytest

from gridwright.core.errors import ConflictError, NotFoundError, ValidationFailedError
from gridwright.design.spec import FeederDesignSpec
from gridwright.domain.enums import DesignStatus, DeviceType, EquipmentType, HierarchyLevel, NetworkMode
from gridwright.domain.hierarchy import Feeder
from gridwright.services.container import Services, params_from_profile
from gridwright.services.hierarchy_service import feeder_views
from gridwright.store.memory import MemoryStore


def _walk(nodes: list[dict]) -> list[dict]:
    return [x for n in nodes for x in (n, *_walk(n["children"]))]


async def _chain(services: Services) -> None:
    h = services.hierarchy
    await h.create(HierarchyLevel.CIRCLE, {"name": "East"})
    await h.create(HierarchyLevel.DIVISION, {"name": "Eastgate", "circle_code": "EAST"})
    await h.create(HierarchyLevel.SUB_DIVISION, {"name": "Eastgate North", "division_code": "EASTGATE"})
    await h.create(
        HierarchyLevel.SUBSTATION,
        {
            "code": "SHDN",
            "name": "Eastgate North Grid",
            "sub_division_code": "EASTGATE_NORTH",
            "location": [77.29, 28.68],
            "source_equipment_ids": ["RIVERSIDE GRID_11KV"],
        },
    )


class TestHierarchy:
    async def test_create_chain_and_tree(self, services: Services) -> None:
        await _chain(services)
        tree = await services.hierarchy.tree()
        east = next(c for c in tree if c["code"] == "EAST")
        assert east["children"][0]["children"][0]["children"][0]["code"] == "SHDN"

    async def test_tree_says_where_each_feeder_can_be_drawn(self, services: Services) -> None:
        tree = await services.hierarchy.tree()
        feeders = [n for n in _walk(tree) if n["level"] == "feeder"]
        assert feeders and all({"has_map", "has_sld"} <= f.keys() for f in feeders)
        one = next(f for f in feeders if f["code"] == "RVSD-11KV-000001")
        assert (one["has_map"], one["has_sld"]) == (True, True)  # georeferenced CYME feeder

    def test_feeder_views_rule(self) -> None:
        geo = Feeder(code="F", name="F", substation_code="S")
        sch = geo.model_copy(update={"mode": NetworkMode.SCHEMATIC})
        assert feeder_views(geo, 10, 10) == (True, True)
        assert feeder_views(geo, 0, 0) == (True, False)  # empty: started on the map
        assert feeder_views(geo, 10, 0) == (False, True)  # no coordinates: SLD only
        assert feeder_views(sch, 10, 10) == (False, True)
        assert feeder_views(sch, 0, 0) == (False, True)

    async def test_parent_must_exist_and_codes_unique(self, services: Services) -> None:
        with pytest.raises(NotFoundError, match="Parent"):
            await services.hierarchy.create(HierarchyLevel.DIVISION, {"name": "X", "circle_code": "NOPE"})
        await services.hierarchy.create(HierarchyLevel.CIRCLE, {"name": "West"})
        with pytest.raises(ConflictError):
            await services.hierarchy.create(HierarchyLevel.CIRCLE, {"name": "west"})

    async def test_delete_requires_cascade(self, services: Services) -> None:
        await _chain(services)
        with pytest.raises(ConflictError, match="cascade"):
            await services.hierarchy.delete(HierarchyLevel.CIRCLE, "EAST")
        deleted = await services.hierarchy.delete(HierarchyLevel.CIRCLE, "EAST", cascade=True)
        assert "substation:SHDN" in deleted
        assert await services.hierarchy.search("Eastgate") == []

    async def test_search(self, services: Services) -> None:
        hits = await services.hierarchy.search("hilltop grid")
        assert hits[0].code == "HLTP"
        assert (await services.hierarchy.search("feeder one"))[0].code == "RVSD-11KV-000001"

    async def test_update(self, services: Services) -> None:
        updated = await services.hierarchy.update(HierarchyLevel.SUBSTATION, "RVSD", {"capacity_mva": 50})
        assert updated.capacity_mva == 50  # type: ignore[union-attr]


class TestNetworks:
    async def test_create_feeder_and_tie(self, services: Services) -> None:
        spec = FeederDesignSpec(
            substation_code="RVSD", name="Elm Grove", dt_count=12, tie={"to_feeder": "HLTP-11KV-000002"}
        )
        result = await services.networks.create_feeder(spec)
        assert result.validation["passed"], result.validation
        net = await services.networks.get(result.feeder.code)
        assert services.sld is not None
        sld = await services.sld.get(result.feeder.code)
        assert set(sld.diagram.node_anchors()) == {n.id for n in net.nodes}
        tie_node = next(n for n in net.nodes if n.label and n.label.startswith("Tie"))
        other = await services.networks.get("HLTP-11KV-000002")
        assert tie_node.id in {n.id for n in other.nodes}
        h = await services.hierarchy.get()
        assert h.feeder(result.feeder.code) is not None

    async def test_geo_needs_location(self, services: Services) -> None:
        await services.hierarchy.update(HierarchyLevel.SUBSTATION, "HLTP", {"location": None})
        with pytest.raises(ValidationFailedError, match="location"):
            await services.networks.create_feeder(FeederDesignSpec(substation_code="HLTP", name="X"))

    async def test_apply_undo_history(self, services: Services) -> None:
        code = "RVSD-11KV-000001"
        before = await services.networks.get(code)
        result = await services.networks.apply(
            code,
            [{"op": "update_device", "type": "switch", "id": "SW-2", "state": "open"}],
            summary="open SW-2",
        )
        assert result.summary["open_points"] == 2
        assert result.validation is not None
        undo = await services.networks.undo(code)
        assert undo.summary["open_points"] == 1
        after = await services.networks.get(code)
        assert sorted(after.devices, key=lambda d: d.uid) == sorted(before.devices, key=lambda d: d.uid)
        history = await services.networks.history(code)
        assert history[0].actor == "undo" and history[1].undone

    async def test_auto_fix(self, services: Services) -> None:
        code = "RVSD-11KV-000001"
        await services.networks.apply(
            code, [{"op": "update_device", "type": "cable", "id": "S1", "length_m": 5000}]
        )
        report = await services.networks.validate(code, rule_ids=["GEO-002"])
        assert report.findings
        fixed = await services.networks.auto_fix(code, ["GEO-002"])
        assert fixed is not None
        assert (await services.networks.validate(code, rule_ids=["GEO-002"])).findings == []
        assert await services.networks.auto_fix(code, ["GEO-002"]) is None

    async def test_status_mode_loadflow_boq(self, services: Services) -> None:
        code = "RVSD-11KV-000001"
        assert (
            await services.networks.set_status(code, DesignStatus.APPROVED)
        ).status is DesignStatus.APPROVED
        lf = await services.networks.load_flow(code)
        assert lf.converged
        boq = await services.networks.bill_of_quantities(code)
        assert boq["items"]["transformer:1P_6.35/0.24KV_25KVA"] == 1
        assert services.sld is not None
        relayout = await services.sld.relayout(code)
        assert relayout.diagram.source.value == "auto" and relayout.diagram.elements


class TestEquipment:
    async def test_search_and_recommend(self, services: Services) -> None:
        cables = await services.equipment.search(EquipmentType.CABLE)
        assert "NA" not in {c.id for c in cables}
        assert "NA" in {
            c.id for c in await services.equipment.search(EquipmentType.CABLE, include_placeholders=True)
        }
        recs = await services.equipment.recommend(EquipmentType.TRANSFORMER, load_kva=500, phases=3)
        assert recs[0].equipment.id == "3P_11/0.415KV_630KVA"
        cable_recs = await services.equipment.recommend(EquipmentType.CABLE, load_kva=5000, phases=3)
        assert cable_recs[0].equipment.id == "11KV_3P_300_AL_XLPE"
        assert (await services.equipment.stats())["by_type"]["fuse"] == 1


async def test_workspace_persists(tmp_path: Path, seeded_store: MemoryStore) -> None:
    path = tmp_path / "ws.nahb"
    seeded_store.workspace = path
    await seeded_store.save_network(await seeded_store.get_network("RVSD-11KV-000001"))
    await seeded_store.flush()
    reloaded = MemoryStore(path)
    assert {f.code for f in (await reloaded.hierarchy()).feeders} == {"RVSD-11KV-000001", "HLTP-11KV-000002"}
    assert len(await reloaded.library()) == len(await seeded_store.library())
    net = await reloaded.get_network("RVSD-11KV-000001")
    assert any(d.type is DeviceType.TRANSFORMER for d in net.devices)


def test_params_from_profile() -> None:
    params = params_from_profile({"envelope": {"transformers": {"max": 99}, "installed_kva": {"max": 5000}}})
    assert params.max_transformers == 99 and params.max_installed_kva == 5000
