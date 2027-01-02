"""Read-only fetch of a feeder from the Gridwright API, for MCP clients that only know a feeder code."""

from __future__ import annotations

import os
from typing import Any

import httpx

from gridwright_study.errors import InvalidRequest

# platform device type -> equipment library type (gridwright EquipmentType.for_device)
EQUIPMENT_TYPE = {
    "cable": "cable",
    "overhead_line": "overhead_line",
    "transformer": "transformer",
    "breaker": "breaker",
    "switch": "switch",
    "fuse": "fuse",
    "recloser": "recloser",
    "sectionalizer": "sectionalizer",
    "shunt_capacitor": "shunt_capacitor",
    "regulator": "regulator",
}


#: Scenario operations that name equipment, and the library types it may be.
NAMED_BY = {"replace_conductor": ("cable", "overhead_line"), "replace_transformer": ("transformer",)}


def scenario_equipment(scenario: dict[str, Any] | None) -> set[tuple[str, str]]:
    """Library items a scenario asks for; they need not be in use on the feeder."""
    return {
        (etype, str(e["equipment_id"]))
        for e in (scenario or {}).get("edits") or []
        if isinstance(e, dict) and e.get("equipment_id")
        for etype in NAMED_BY.get(str(e.get("op")), ())
    }


def fetch_feeder(
    base_url: str, code: str, timeout: float = 30.0, scenario: dict[str, Any] | None = None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The network and the equipment it uses, plus what the scenario asks for."""
    headers = {}
    if key := os.environ.get("GRIDWRIGHT_STUDY_GRIDWRIGHT_API_KEY"):
        headers["X-API-Key"] = key
    base = base_url.rstrip("/") + "/api/v1"
    with httpx.Client(timeout=httpx.Timeout(timeout, connect=3.0), headers=headers) as client:
        r = client.get(f"{base}/feeders/{code}/network")
        if r.status_code == 404:
            raise InvalidRequest(f"The platform has no feeder {code!r}")
        r.raise_for_status()
        network = r.json()
        wanted = {
            (EQUIPMENT_TYPE[d["type"]], d["equipment_id"])
            for d in network.get("devices", [])
            if d.get("equipment_id") and d["type"] in EQUIPMENT_TYPE
        }
        src = network.get("source") or {}
        if src.get("equipment_id"):
            wanted.add(("source", src["equipment_id"]))
        wanted |= scenario_equipment(scenario)
        items = []
        for etype, eid in sorted(wanted):
            er = client.get(f"{base}/equipment/{etype}/{eid}")
            if er.status_code == 200:
                items.append(er.json())
    return network, items
