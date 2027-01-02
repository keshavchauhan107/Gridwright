"""Content identity for the network and library supplied to both a study and a DSS export."""

from __future__ import annotations

import hashlib
import json
from typing import Any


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
    equipment = _in_use(equipment, network, substation)
    inputs = {"network": network, "equipment": equipment, "substation": substation}
    canonical = json.dumps(inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
