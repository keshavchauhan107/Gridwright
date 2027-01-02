from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

import pytest

from gridwright.domain.enums import DeviceType, SwitchState
from gridwright.domain.hierarchy import Feeder
from gridwright.domain.network import Device, FeederNetwork
from gridwright.formats.nahb import NahbDocument
from gridwright.importers.cyme import CymeImportResult
from gridwright.knowledge.service import KnowledgeService
from gridwright.services import geojson
from gridwright.services.container import Services
from gridwright.services.geojson import View, feeder_to_geojson
from gridwright.store.memory import MemoryStore


def test_feeder_geojson(cyme_result: CymeImportResult) -> None:
    net = next(n for n in cyme_result.networks if n.feeder_code == "RVSD-11KV-000001")
    fc = feeder_to_geojson(net)
    assert fc["type"] == "FeatureCollection"
    sections = {f["properties"]["id"]: f for f in fc["features"] if f["properties"]["layer"] == "section"}
    assert set(sections) == {"S1", "S2", "S3", "S4", "S5"}
    s1 = sections["S1"]
    assert len(s1["geometry"]["coordinates"]) == 4  # from + 2 vertices + to
    assert s1["properties"]["kind"] == "breaker"
    assert s1["properties"]["equipment_id"] == "11KV_3P_300_AL_XLPE"
    assert sections["S5"]["properties"]["open"] is True
    assert sections["S3"]["properties"]["kind"] == "transformer"

    devices = {f["id"]: f for f in fc["features"] if f["properties"]["layer"] == "device"}
    dt = devices["transformer:DT-3"]
    assert dt["geometry"]["coordinates"] == sections["S3"]["geometry"]["coordinates"][-1]  # at the to-end
    assert devices["fuse:FU-3"]["geometry"]["coordinates"] == sections["S3"]["geometry"]["coordinates"][0]
    assert any(f["properties"]["layer"] == "source" for f in fc["features"])
    assert fc["properties"]["transformers"] == 1


def test_schematic_view_lays_out_imported_feeder(cyme_result: CymeImportResult) -> None:
    """Imported feeders have only map coordinates; the schematic view lays out their SLD on the fly."""
    net = next(n for n in cyme_result.networks if n.feeder_code == "RVSD-11KV-000001")
    fc = feeder_to_geojson(net, View.SCHEMATIC)
    sections = [f for f in fc["features"] if f["properties"]["layer"] == "section"]
    assert len(sections) == len(net.sections)
    assert fc["bbox"] is not None


async def test_memory_store_rebuilds_only_the_changed_feeder_of_the_overview(
    cyme_result: CymeImportResult, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = MemoryStore(document=NahbDocument(hierarchy=cyme_result.hierarchy, networks=cyme_result.networks))
    converted: list[str] = []
    convert = geojson.overview_features

    def counted(net: FeederNetwork) -> list[dict[str, Any]]:
        converted.append(net.feeder_code)
        return convert(net)

    monkeypatch.setattr(geojson, "overview_features", counted)
    networks = {n.feeder_code: n for n in cyme_result.networks}
    etag, collection = await store.overview()
    assert etag and collection == geojson.overview_collection(cyme_result.hierarchy.feeders, networks)
    assert len(converted) == len(set(converted)) > 1

    converted.clear()
    assert await store.overview() == (etag, collection)
    assert converted == []  # nothing changed

    code = collection["features"][0]["properties"]["feeder"]
    net = await store.get_network(code)
    section = next(s for s in net.sections if f"section:{s.id}" == collection["features"][0]["id"])
    switch = Device(id="SW-T", type=DeviceType.SWITCH, section_id=section.id, state=SwitchState.OPEN)
    await store.save_network(net.model_copy(update={"devices": [*net.devices, switch]}))
    etag2, changed = await store.overview()
    assert etag2 != etag and converted == [code]
    opened = {f["id"] for f in changed["features"] if f["properties"].get("open")}
    assert f"section:{section.id}" in opened

    await store.delete_entity(Feeder, code)
    _, without = await store.overview()
    assert converted == [code]
    assert code not in {f["properties"]["feeder"] for f in without["features"]}


async def turns_during(work: Coroutine[Any, Any, Any]) -> int:
    """How often the event loop could do something else while ``work`` ran."""
    task, turns = asyncio.ensure_future(work), 0
    while not task.done():
        await asyncio.sleep(0)
        turns += 1
    await task
    return turns


async def test_other_requests_get_a_turn_between_feeders(services: Services) -> None:
    """Both run at start-up over every feeder, which takes seconds on a large network."""
    feeders = len((await services.store.hierarchy()).feeders)
    assert feeders > 1
    assert await turns_during(services.store.overview()) > feeders
    assert await turns_during(services.store.overview()) <= 2  # cached
    assert await turns_during(KnowledgeService(services).build()) > feeders
