"""Result figures from power-flow solves: changes between two solves, worst points, load per node."""

from __future__ import annotations

from typing import Any

from gridwright_study.core.engine import Engine, Snapshot
from gridwright_study.core.feeder import Feeder
from gridwright_study.core.overlay import marker

NUMERIC_SKIP = {"converged", "iterations"}


def delta(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """b - a for every numeric figure both have (booleans and counters of the solver left out)."""
    out: dict[str, Any] = {}
    for k, v in b.items():
        if k in NUMERIC_SKIP or isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        if isinstance(a.get(k), (int, float)) and not isinstance(a.get(k), bool):
            out[k] = round(v - a[k], 5)
    return out


def node_load_kw(engine: Engine) -> dict[str, float]:
    """Customer load per node in the compiled circuit (kW)."""
    out: dict[str, float] = {}
    for info in engine.names.loads.values():
        out[info["node"]] = out.get(info["node"], 0.0) + float(info["kw"])
    return out


def worst(feeder: Feeder, snap: Snapshot) -> list[dict[str, Any]]:
    """The extreme points of a solve with their map position, for the map to fly to."""
    m = snap.metrics()
    out = []
    for metric, key, prefix in (
        ("min_voltage_pu", "min_voltage_node", "node:"),
        ("max_voltage_pu", "max_voltage_node", "node:"),
        ("max_line_loading_pct", "max_line_loading_section", "section:"),
        ("max_transformer_loading_pct", "max_transformer_loading_device", ""),
    ):
        if key in m:
            ident = f"{prefix}{m[key]}"
            mk = marker(feeder, ident, "worst", "")
            out.append(
                {
                    "metric": metric,
                    "id": ident,
                    "value": m[metric],
                    "lonlat": mk["geometry"]["coordinates"] if mk else None,
                }
            )
    return out
