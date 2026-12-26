"""Rule book and validation history over the API (in-memory adapters)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gridwright.config import Settings
from gridwright.main import create_app
from gridwright.rules.rulebook import builtin_rulebook
from gridwright.services.bootstrap import import_cim_reference
from gridwright.services.container import build_services
from gridwright.store.memory import MemoryStore

API = "/api/v1"
FEEDER = "RVSD-11KV-000001"


@pytest.fixture
def client(test_settings: Settings, seeded_store: MemoryStore) -> Iterator[TestClient]:
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        yield c


def test_rulebook_and_rules(client: TestClient) -> None:
    book = client.get(f"{API}/rulebook").json()
    assert book["version"] == builtin_rulebook().version and book["rules"] == len(builtin_rulebook().rules)
    rules = {r["id"]: r for r in client.get(f"{API}/rules").json()}
    prot = rules["PROT-003"]
    assert prot["parameters"] == {"fuse_ratio_min": 1.5, "fuse_ratio_max": 3.0}
    assert prot["sources"] and prot["rationale"] and prot["references"]
    assert {r["category"] for r in client.get(f"{API}/rules", params={"category": "der"}).json()} == {"der"}
    assert client.get(f"{API}/rules/NOPE-001").status_code == 404


def test_operator_changes_rule_and_validation_follows(client: TestClient) -> None:
    before = client.post(f"{API}/feeders/{FEEDER}/validate", json={}).json()
    assert "NAME-001" in before["rules_run"]

    r = client.patch(f"{API}/rules/NAME-001", json={"enabled": False})
    assert r.status_code == 200 and r.json()["enabled"] is False and r.json()["customised"] is True
    r = client.patch(f"{API}/rules/PROT-003", json={"param_overrides": {"fuse_ratio_max": 2.5}})
    assert r.json()["parameters"]["fuse_ratio_max"] == 2.5
    assert (
        client.patch(f"{API}/rules/PROT-003", json={"param_overrides": {"nominal_kv": 33}}).status_code == 422
    )
    assert client.get(f"{API}/rulebook").json()["customised"] == ["NAME-001", "PROT-003"]

    after = client.post(f"{API}/feeders/{FEEDER}/validate", json={}).json()
    assert "NAME-001" not in after["rules_run"]
    changes = client.get(f"{API}/rules/NAME-001/changes").json()
    assert changes[0]["actor"] == "api" and changes[0]["change"] == {"enabled": False, "reset": False}


def test_validation_history(client: TestClient) -> None:
    assert client.get(f"{API}/feeders/{FEEDER}/validations").json() == []
    report = client.post(f"{API}/feeders/{FEEDER}/validate", json={}).json()
    (run,) = client.get(f"{API}/feeders/{FEEDER}/validations").json()
    assert run["trigger"] == "manual" and run["findings"] is None
    assert run["counts"] == report["counts"] and run["rulebook_version"] == builtin_rulebook().version
    detail = client.get(f"{API}/validations/{run['id']}").json()
    assert len(detail["findings"]) == len(report["findings"])
    assert client.get(f"{API}/validations/00000000-0000-0000-0000-000000000000").status_code == 404


async def test_edits_and_creation_are_validated_and_recorded(
    test_settings: Settings, seeded_store: MemoryStore
) -> None:
    services = build_services(test_settings, seeded_store)
    await services.networks.apply(
        FEEDER, [{"op": "update_node", "id": (await services.networks.get(FEEDER)).nodes[0].id, "label": "x"}]
    )
    (run,) = await services.rulebook.history(FEEDER)
    assert run.trigger == "edit" and run.actor == "user"


async def test_cim_import_records_validation_runs(
    test_settings: Settings, seeded_store: MemoryStore, cim_export: Path
) -> None:
    services = build_services(test_settings, seeded_store)
    assert await import_cim_reference(services, cim_export) == 1
    (run,) = await services.rulebook.history("CIM100-17.28KV-000042")
    assert run.trigger == "import" and run.actor == "cim-import"
    h = await services.hierarchy.get()
    assert any(c.code == "CIMREF" for c in h.regions)
