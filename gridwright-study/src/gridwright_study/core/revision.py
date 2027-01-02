"""Content identity for the network and library supplied to both a study and a DSS export."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any


def _by_id(items: Any) -> Any:
    """Elements in a fixed order: one removed and put back (an undo) leaves the network what it was."""
    if not isinstance(items, list) or not all(isinstance(i, dict) and "id" in i for i in items):
        return items
    return sorted(items, key=lambda i: (str(i.get("type") or ""), str(i["id"])))


def _ordered(network: dict[str, Any]) -> dict[str, Any]:
    return {k: _by_id(v) for k, v in network.items()}


def _in_use(equipment: list[dict[str, Any]], *parts: Any) -> list[dict[str, Any]]:
    """The equipment that ``parts`` (network, substation) name. What a scenario borrows from the library is part of
    the question, not of the network: with it, an unchanged network would look edited."""
    used: set[str] = set()
    queue = list(parts)
    while queue:
        part = queue.pop()
        if isinstance(part, dict):
            used.add(str(part.get("equipment_id")))
            queue.extend(part.values())
        elif isinstance(part, list):
            queue.extend(part)
    return [item for item in equipment if str(item.get("id")) in used]


def input_revision(
    network: dict[str, Any] | list[dict[str, Any]],
    equipment: list[dict[str, Any]],
    substation: dict[str, Any] | None = None,
) -> str:
    """SHA-256 of the network, its equipment and the substation: what a planner edits. Load profiles, options, limits
    and the scenario are the question asked about it, and are not part of it. The order of elements does not count,
    nor does equipment that only a scenario names."""
    inputs = {
        "network": [_ordered(n) for n in network] if isinstance(network, list) else _ordered(network),
        "equipment": _by_id(_in_use(equipment, network, substation)),
        "substation": substation,
    }
    canonical = json.dumps(inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def request_revision(request: Mapping[str, Any]) -> str:
    """The same, of a study request or any body with ``network`` or ``networks``."""
    return input_revision(
        request.get("networks") or request.get("network") or {},
        request.get("equipment") or [],
        request.get("substation"),
    )
