"""Read the CIM terminal export (``combined.csv`` / ``connectivity.csv``).

Each row is one *oriented terminal* of a ConductingEquipment: the equipment (``conducting_equipmentid``),
its ConnectivityNode, and the upstream and downstream nodes of the edge it forms. Electrical attributes are
flattened into prefixed columns (``aclinesegment_*``, ``switch_*``, ``xfrmr*``, ``load_*``, ``sgen_*``, ...);
``combined.csv`` adds the geometry features as a JSON list. Missing values are the literal ``NULL``.

Synthetic node ids mark nodes that only exist inside the export:

* ``cbr_<n>``      the circuit-head breaker's source-side node (the feeder head)
* ``-888888<n>``   the breaker's load-side bus
* ``-999999<n>``   a transformer's secondary (loads and DER connect here)
* ``-777777<n>``   the far end of single-terminal equipment (capacitors, end bells, tie cables)
* ``-666666<n>``   a line regulator's output
"""

from __future__ import annotations

import ast
import csv
import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

NULL = "NULL"
COMBINED = "combined.csv"
CONNECTIVITY = "connectivity.csv"
_BULKY = frozenset({"geometry", "asset_properties", "library_props"})  # parsed separately or duplicated


def text(value: str | None) -> str | None:
    return None if value in (None, "", NULL) else value


def number(value: str | None) -> float | None:
    v = text(value)
    if v is None:
        return None
    try:
        return float(v)
    except ValueError:
        return None


def per_phase_sum(value: str | None) -> float:
    """Sum of a per-phase list such as ``"0.016667,0.016667,0.016667"``."""
    v = text(value)
    if v is None:
        return 0.0
    total = 0.0
    for part in v.split(","):
        try:
            total += float(part)
        except ValueError:
            continue
    return total


def phases(value: str | None) -> str | None:
    """Phase letters without the neutral (``"ABCN"`` -> ``"ABC"``)."""
    v = text(value)
    return "".join(sorted(set(v.upper()) & set("ABC"))) or None if v else None


@dataclass(frozen=True, slots=True)
class GeoFeature:
    feature_type: str  # ROUTE, LOCATION, PIN1, PIN2, CONNECTOR, ...
    geometry_type: str  # Point, LineString, Polygon
    coordinates: Any


@dataclass(frozen=True, slots=True)
class TerminalRow:
    feeder_mrid: str
    circuit_key: str
    equipment_id: str
    node_id: str
    linked_type: str
    upstream: str | None
    downstream: str | None
    values: dict[str, str]
    geometry: tuple[GeoFeature, ...] = ()

    def get(self, column: str) -> str | None:
        return text(self.values.get(column))

    def num(self, column: str) -> float | None:
        return number(self.values.get(column))


def _features(raw: str | None) -> tuple[GeoFeature, ...]:
    if text(raw) is None:
        return ()
    features = []
    for item in json.loads(raw or "[]"):
        coords = item.get("geometry_coordinates")
        try:
            geometry = ast.literal_eval(coords) if isinstance(coords, str) else coords
        except (ValueError, SyntaxError):
            continue
        if isinstance(geometry, dict) and "coordinates" in geometry:
            features.append(
                GeoFeature(
                    str(item.get("feature_type", "")),
                    str(geometry.get("type", item.get("geometry_type", ""))),
                    geometry["coordinates"],
                )
            )
    return tuple(features)


def locate(directory: Path) -> Path:
    """The terminal file of a CIM export folder (``combined.csv`` preferred: it carries geometry)."""
    for name in (COMBINED, CONNECTIVITY):
        if (directory / name).is_file():
            return directory / name
    raise FileNotFoundError(f"No {COMBINED} or {CONNECTIVITY} in {directory}")


def read_terminals(path: Path) -> Iterator[TerminalRow]:
    csv.field_size_limit(min(sys.maxsize, 2**31 - 1))  # geometry and property columns are long
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            yield TerminalRow(
                feeder_mrid=row["feeder_mrid"],
                circuit_key=row["circuit_key"],
                equipment_id=row["conducting_equipmentid"],
                node_id=row["connectivity_nodeid"],
                linked_type=row["linked_equiptype"],
                upstream=text(row.get("upstream_connectivitynodeid")),
                downstream=text(row.get("downstream_connectivitynodeid")),
                values={k: v for k, v in row.items() if v not in ("", NULL) and k not in _BULKY},
                geometry=_features(row.get("geometry")),
            )
