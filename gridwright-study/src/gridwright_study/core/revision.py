"""Content identity for the network and library supplied to both a study and a DSS export."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def input_revision(
    network: dict[str, Any] | list[dict[str, Any]],
    equipment: list[dict[str, Any]],
    substation: dict[str, Any] | None = None,
) -> str:
    inputs = {"network": network, "equipment": equipment, "substation": substation}
    canonical = json.dumps(inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
