"""Result figures from power-flow solves: changes between two solves, worst points, load per node."""

from __future__ import annotations

from typing import Any

from gridwright_study.core.engine import Engine, Snapshot
from gridwright_study.core.feeder import Feeder
from gridwright_study.core.overlay import marker

NUMERIC_SKIP = {"converged", "iterations"}


def capacity(feeder: Feeder, snap: Snapshot, limits: dict[str, float]) -> dict[str, Any]:
    """Signed distances to each limit, separate from violations and from one another by unit."""
    thermal: list[dict[str, Any]] = []
    voltage: list[dict[str, Any]] = []
    m = snap.metrics()
    for kind, key, prefix, rating in (
        ("line", "max_line_loading_section", "section:", "line"),
        ("transformer", "max_transformer_loading_device", "", "transformer"),
        ("substation", None, "node:", "transformer"),
    ):
        value = snap.substation_loading_pct if key is None else m.get(f"max_{kind}_loading_pct")
        if value is None:
            continue
        limit = limits[f"{rating}_loading_max_pct"]
        thermal.append(
            {
                "kind": kind,
                "id": prefix + (feeder.head if key is None else m[key]),
                "loading_pct": round(value, 2),
                "limit_pct": limit,
                "margin_pp": round(limit - value, 2),
            }
        )
    for bound, sign in (("min", 1), ("max", -1)):
        value = m.get(f"{bound}_voltage_pu")
        if value is None:
            continue
        limit = limits[f"v{bound}_pu"]
        voltage.append(
            {
                "bound": bound,
                "id": "node:" + m[f"{bound}_voltage_node"],
                "voltage_pu": value,
                "limit_pu": limit,
                "margin_pu": round(sign * (value - limit), 5),
            }
        )

    # Use actual switch positions after scenario edits. Only list disconnected nodes behind a
    # verified open boundary. A zero-voltage reading alone does not establish isolation.
    dark = set(snap.off_nodes) | set(snap.dead_nodes)
    isolated: set[str] = set()
    boundaries = []
    for uid, sid in sorted(snap.open_switches.items()):
        sec = feeder.sections[sid]
        ends = {sec.from_node, sec.to_node}
        if len(ends & dark) == 1 and any(snap.node_vmax_pu.get(n, 0) > 0.05 for n in ends):
            isolated.update(ends & dark)
            boundaries.append({"id": uid, "section_id": sid})
    if isolated:
        adjacent: dict[str, list[str]] = {}
        for sec in feeder.sections.values():
            if sec.from_node in dark and sec.to_node in dark:
                adjacent.setdefault(sec.from_node, []).append(sec.to_node)
                adjacent.setdefault(sec.to_node, []).append(sec.from_node)
        pending = list(isolated)
        while pending:
            node = pending.pop()
            for other in adjacent.get(node, []):
                if other not in isolated:
                    isolated.add(other)
                    pending.append(other)
    loads: dict[str, float] = {}
    for load in feeder.loads:
        nid = feeder.load_node(load)
        if nid and nid in isolated and load.get("kva") is not None:
            loads[nid] = loads.get(nid, 0.0) + float(load["kva"])
    return {
        "thermal": sorted(thermal, key=lambda row: row["margin_pp"]),
        "voltage": sorted(voltage, key=lambda row: row["margin_pu"]),
        "isolated_nodes": sorted(isolated),
        "open_boundaries": boundaries,
        "isolated_loads": [{"node": n, "kva": round(v, 3)} for n, v in sorted(loads.items())],
    }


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
