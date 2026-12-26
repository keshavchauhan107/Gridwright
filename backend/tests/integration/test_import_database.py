"""An import with a grid in the database: replacing the network, the grid API, CIM export, the study request.

Runs on SQLite, and on PostgreSQL with GRIDWRIGHT_TEST_DATABASE_URL (see test_postgres.py).
"""

from __future__ import annotations

import io

import pytest
from httpx import ASGITransport, AsyncClient

from gridwright.config import Settings
from gridwright.formats.nahb import NahbDocument, read_nahb
from gridwright.importers.report import ImportReport
from gridwright.main import create_app
from gridwright.services.container import build_services
from gridwright.services.database import load_database_profile
from gridwright.services.gridwright_study_client import GridStudyClient
from gridwright.services.import_service import persist_document
from tests.fixtures.utility import utility_network
from tests.integration.test_postgres import settings  # noqa: F401 - a migrated database with two other feeders

RV01 = "RVS-13.8KV-000001"


Import = tuple[NahbDocument, ImportReport]


@pytest.fixture
def imported() -> Import:
    return utility_network()


async def test_replace_leaves_only_the_import(settings: Settings, imported: Import) -> None:  # noqa: F811
    await persist_document(settings, *imported, replace=True)
    await persist_document(settings, *imported, replace=True)  # again: nothing is left behind or doubled
    services = build_services(settings)
    try:
        await load_database_profile(services)
        h = await services.store.hierarchy()
        assert {f.code for f in h.feeders} == {f.code for f in imported[0].hierarchy.feeders}
        assert {r.code for r in h.regions} == {"DISTRIBUTOR_9999"}
        assert {e.id for e in (await services.store.library()).items} == {
            e.id for e in imported[0].equipment.items
        }
        full = await services.store.full_grid()
        assert full.counts() == imported[0].grid.counts()
        # The rules and the feeder designer now follow this utility.
        assert services.networks.params.nominal_kv == 13.8
        assert services.networks.practice["construction"] == "overhead"
        report = await services.networks.validate(RV01)
        assert not [f for f in report.findings if f.severity.value == "error"], report.findings
    finally:
        await services.close()


async def test_import_beside_other_networks(settings: Settings, imported: Import) -> None:  # noqa: F811
    await persist_document(settings, *imported)
    services = build_services(settings)
    try:
        assert len((await services.store.hierarchy()).feeders) == 4
    finally:
        await services.close()


async def test_study_request_carries_what_the_import_knows(
    settings: Settings,  # noqa: F811
    imported: Import,
) -> None:
    await persist_document(settings, *imported, replace=True)
    services = build_services(settings)
    try:
        one = await GridStudyClient.payload(services, RV01)
        assert one["network"]["source"]["frequency_hz"] == 60
        assert len(one["profiles"]["load"]) == 24 and max(one["profiles"]["load"]) == 1
        assert one["profiles"]["load"].index(1.0) == 19
        assert "residential" in one["profiles"]
        both = await GridStudyClient.payload_substation(services, "RVS")
        assert len(both["networks"]) == 2
        assert both["substation"]["transformer"] == {
            "kva": 20_000, "z_pct": 12.01, "hv_kv": 138.0, "x_r": 24.0, "no_load_loss_kw": 20.0,
        }  # fmt: skip
        assert (
            both["substation"]["mva_sc"] == 5000
        )  # the grid behind the transformer, as in the feeder sources
    finally:
        await services.close()


async def test_grid_api(settings: Settings, imported: Import) -> None:  # noqa: F811
    await persist_document(settings, *imported, replace=True)
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        station = (await client.get("/api/v1/grid", params={"substation": "RVS"})).json()
        assert len(station["power_transformers"]) == 1 and len(station["hv_segments"]) == 2
        feeder = (await client.get("/api/v1/grid", params={"feeder": RV01})).json()
        assert len(feeder["lv_segments"]) == 1 and {s["id"] for s in feeder["structures"]} >= {"P1", "P7"}
        for params in ({}, {"substation": "RVS"}, {"feeder": RV01}):
            document = await client.get("/api/v1/grid/cim.xml", params=params)
            assert document.status_code == 200 and document.headers["X-CIM-Problems"] == "0"
        assert (await client.get("/api/v1/grid/cim.xml", params={"feeder": "NOPE"})).status_code == 404


async def test_export_of_a_feeder_and_of_everything(settings: Settings, imported: Import) -> None:  # noqa: F811
    await persist_document(settings, *imported, replace=True)
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        part = await client.get("/api/v1/files/nahb/export", params={"feeders": RV01})
        doc = read_nahb(io.BytesIO(part.content))
        assert [f.code for f in doc.hierarchy.feeders] == [RV01] and len(doc.hierarchy.substations) == 1
        assert {s.feeder_code for s in doc.grid.lv_segments} == {RV01} and doc.grid.power_transformers
        assert not doc.grid.reference_errors()
        whole = read_nahb(io.BytesIO((await client.get("/api/v1/files/nahb/export")).content))
        assert whole.grid.counts() == imported[0].grid.counts()
        assert len(whole.hierarchy.substations) == len(imported[0].hierarchy.substations)
