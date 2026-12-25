"""Study results -> map overlays (``docs/contracts/overlay.schema.json``).

Values carry the platform's feature ids (``node:<id>``, ``section:<id>``, device uid ``<type>:<id>``) so the map
joins them onto the feeder GeoJSON it already shows. Markers carry their own Point geometry.

Colours: low/bad is warm, high voltage is cool, nominal is neutral. Stops are given as (value, colour); the map
interpolates between them.
"""

from __future__ import annotations

from typing import Any

from gridwright_study.core.engine import Snapshot
from gridwright_study.core.feeder import Feeder

VOLTAGE_LEGEND = {
    "title": "Voltage",
    "kind": "diverging",
    "unit": "pu",
    "worse": "both",
    "stops": [
        [0.90, "#b2182b"],
        [0.95, "#ef8a62"],
        [0.975, "#fddbc7"],
        [1.0, "#e0e0e0"],
        [1.025, "#d1e5f0"],
        [1.05, "#67a9cf"],
        [1.10, "#2166ac"],
    ],
}
LOADING_LEGEND = {
    "title": "Loading",
    "kind": "sequential",
    "unit": "%",
    "worse": "high",
    "stops": [[0, "#1a9850"], [50, "#91cf60"], [80, "#fee08b"], [100, "#fc8d59"], [120, "#d73027"]],
}
DELTA_V_LEGEND = {
    "title": "Voltage change",
    "kind": "diverging",
    "unit": "pu",
    "worse": "none",
    "stops": [[-0.05, "#b2182b"], [-0.01, "#ef8a62"], [0.0, "#e0e0e0"], [0.01, "#67a9cf"], [0.05, "#2166ac"]],
}
DELTA_L_LEGEND = {
    "title": "Loading change",
    "kind": "diverging",
    "unit": "% points",
    "worse": "high",
    "stops": [[-30, "#1a9850"], [-5, "#91cf60"], [0, "#e0e0e0"], [5, "#fc8d59"], [30, "#d73027"]],
}
HOSTING_LEGEND = {
    "title": "PV hosting capacity",
    "kind": "sequential",
    "unit": "kW",
    "worse": "low",
    "stops": [[0, "#d73027"], [500, "#fc8d59"], [1000, "#fee08b"], [2000, "#91cf60"], [5000, "#1a9850"]],
}
PLACEMENTS_LEGEND = {
    "title": "Proposed banks",
    "kind": "sequential",
    "unit": "kvar",
    "worse": "none",
    "stops": [[150, "#9775fa"], [600, "#5f3dc4"]],
}
FAULT_MARGIN_LEGEND = {
    "title": "Protection margin",
    "kind": "diverging",
    "unit": "%",
    "worse": "low",
    "stops": [[-100, "#b2182b"], [0, "#d6604d"], [20, "#fddbc7"], [50, "#a6dba0"], [200, "#1b7837"]],
}
FAULT_CURRENT_LEGEND = {
    "title": "Fault current",
    "kind": "sequential",
    "unit": "kA",
    "worse": "high",
    "stops": [[0, "#deebf7"], [2, "#9ecae1"], [5, "#6baed6"], [10, "#2171b5"], [20, "#08306b"]],
}
LOSSES_LEGEND = {
    "title": "Energy losses",
    "kind": "sequential",
    "unit": "kWh/day",
    "worse": "high",
    "stops": [[0, "#fff5eb"], [5, "#fdd0a2"], [20, "#fd8d3c"], [50, "#d94801"], [150, "#7f2704"]],
}
N1_LEGEND = {
    "title": "Unserved if it trips",
    "kind": "sequential",
    "unit": "kW",
    "worse": "high",
    "stops": [[0, "#1a9850"], [50, "#fee08b"], [250, "#fc8d59"], [1000, "#d73027"], [3000, "#67000d"]],
}
UNBALANCE_LEGEND = {
    "title": "Voltage unbalance",
    "kind": "sequential",
    "unit": "% (V2/V1)",
    "worse": "high",
    "stops": [[0, "#e0f3db"], [0.5, "#a8ddb5"], [1, "#fee08b"], [2, "#fc8d59"], [3, "#d73027"]],
}
THD_LEGEND = {
    "title": "Voltage distortion (THD)",
    "kind": "sequential",
    "unit": "%",
    "worse": "high",
    "stops": [[0, "#e0f3db"], [1.5, "#a8ddb5"], [3, "#fee08b"], [5, "#fc8d59"], [8, "#d73027"]],
}
INTERRUPTIONS_LEGEND = {
    "title": "Expected interruption time",
    "kind": "sequential",
    "unit": "h/yr",
    "worse": "high",
    "stops": [[0, "#1a9850"], [1, "#a6d96a"], [3, "#fee08b"], [6, "#fc8d59"], [12, "#d73027"]],
}
VOLTAGE_DIP_LEGEND = {
    "title": "Voltage dip during the start",
    "kind": "sequential",
    "unit": "%",
    "worse": "high",
    "stops": [[0, "#e0f3db"], [1, "#a8ddb5"], [3, "#fee08b"], [6, "#fc8d59"], [15, "#d73027"]],
}
COORDINATION_LEGEND = {
    "title": "Coordination margin",
    "kind": "diverging",
    "unit": "s",
    "worse": "low",
    "stops": [[-0.5, "#b2182b"], [-0.1, "#ef8a62"], [0, "#fddbc7"], [0.2, "#a6dba0"], [0.5, "#1b7837"]],
}
ARC_FLASH_LEGEND = {
    "title": "Arc-flash incident energy",
    "kind": "sequential",
    "unit": "cal/cm\u00b2",
    "worse": "high",
    "stops": [[0, "#e0f3db"], [1.2, "#a8ddb5"], [4, "#fee08b"], [8, "#fc8d59"], [25, "#d73027"], [40, "#67000d"]],
}
YEARLY_LOSSES_LEGEND = {
    "title": "Energy losses per year",
    "kind": "sequential",
    "unit": "MWh/yr",
    "worse": "high",
    "stops": [[0, "#fff5eb"], [2, "#fdd0a2"], [7, "#fd8d3c"], [20, "#d94801"], [50, "#7f2704"]],
}
ISLAND_LEGEND = {
    "title": "Island voltage (grey: outside the island)",
    "kind": "diverging",
    "unit": "pu",
    "worse": "both",
    "stops": [
        [0.85, "#bdbdbd"],
        [0.8999, "#bdbdbd"],
        [0.9, "#d73027"],
        [0.95, "#fee08b"],
        [1.0, "#1a9850"],
        [1.05, "#fee08b"],
        [1.1, "#d73027"],
    ],
}
LEGENDS = {
    "voltage": VOLTAGE_LEGEND,
    "loading": LOADING_LEGEND,
    "delta_voltage": DELTA_V_LEGEND,
    "delta_loading": DELTA_L_LEGEND,
    "hosting_kw": HOSTING_LEGEND,
    "placements": PLACEMENTS_LEGEND,
    "fault_margin": FAULT_MARGIN_LEGEND,
    "fault_current": FAULT_CURRENT_LEGEND,
    "losses": LOSSES_LEGEND,
    "n1_unserved": N1_LEGEND,
    "unbalance": UNBALANCE_LEGEND,
    "thd": THD_LEGEND,
    "interruptions": INTERRUPTIONS_LEGEND,
    "voltage_dip": VOLTAGE_DIP_LEGEND,
    "coordination": COORDINATION_LEGEND,
    "arc_flash": ARC_FLASH_LEGEND,
    "yearly_losses": YEARLY_LOSSES_LEGEND,
    "island": ISLAND_LEGEND,
}


def _point(feeder: Feeder, element_id: str) -> list[float] | None:
    kind, _, ident = element_id.partition(":")
    if kind == "node":
        ll = feeder.node_lonlat.get(ident)
        return list(ll) if ll else None
    if kind == "section":
        sec = feeder.sections.get(ident)
    else:
        dev = feeder.device(element_id) or feeder.device(ident, kind)
        sec = feeder.sections.get(dev["section_id"]) if dev else None
    if not sec:
        return None
    a, b = feeder.node_lonlat.get(sec.from_node), feeder.node_lonlat.get(sec.to_node)
    if a and b:
        return [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]
    return list(a or b) if (a or b) else None


def marker(feeder: Feeder, element_id: str, kind: str, label: str, size: float | None = None) -> dict[str, Any] | None:
    pt = _point(feeder, element_id)
    if pt is None:
        return None
    props: dict[str, Any] = {"kind": kind, "label": label, "ref": element_id}
    if size is not None:
        props["size"] = size
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": pt}, "properties": props}


def _values(data: dict[str, float], prefix: str, digits: int, unit: str, worst_high: bool) -> list[dict[str, Any]]:
    ordered = sorted(data.items(), key=lambda kv: kv[1], reverse=worst_high)
    out = []
    for rank, (ident, v) in enumerate(ordered, 1):
        ref = ident if ":" in ident and prefix == "" else f"{prefix}{ident}"
        out.append({"id": ref, "value": round(v, digits), "rank": rank, "label": f"{v:.{digits}f} {unit}"})
    return out


def build(
    study_id: str,
    feeder: Feeder,
    level: float,
    snap: Snapshot,
    base: Snapshot | None,
    markers: list[dict[str, Any]],
    limits: dict[str, float],
) -> dict[str, dict[str, Any]]:
    """All overlays for one load level. ``base`` given = a scenario, so delta overlays are added."""
    live = {n: v for n, v in snap.node_vmin_pu.items() if v > 0.05}
    lines = dict(snap.section_loading_pct)
    trs = dict(snap.transformer_loading_pct)

    def overlay(name: str, values: list[dict[str, Any]], extra_markers: list[dict[str, Any]]) -> dict[str, Any]:
        legend = dict(LEGENDS[name])
        if name == "voltage":
            legend["limits"] = [limits["vmin_pu"], limits["vmax_pu"]]
        if name == "loading":
            legend["limits"] = [limits["line_loading_max_pct"]]
        return {
            "study_id": study_id,
            "name": name,
            "feeder": feeder.code,
            "level": level,
            "legend": legend,
            "values": values,
            "markers": {"type": "FeatureCollection", "features": [m for m in extra_markers if m]},
        }

    worst: list[dict[str, Any]] = []
    if live:
        n = min(live, key=live.__getitem__)
        worst.append(marker(feeder, f"node:{n}", "worst", f"lowest {live[n]:.3f} pu") or {})
        hi = max(live, key=lambda k: snap.node_vmax_pu.get(k, 0))
        if snap.node_vmax_pu.get(hi, 0) > limits["vmax_pu"]:
            worst.append(marker(feeder, f"node:{hi}", "worst", f"highest {snap.node_vmax_pu[hi]:.3f} pu") or {})
    if lines:
        s = max(lines, key=lines.__getitem__)
        worst.append(marker(feeder, f"section:{s}", "worst", f"{lines[s]:.0f}% loaded") or {})
    worst = [w for w in worst if w]

    def by_section(node_values: dict[str, float]) -> dict[str, float]:
        """A section takes the value of its downstream node, so lines carry the voltage colour too."""
        return {
            sid: node_values[sec.downstream] for sid, sec in feeder.sections.items() if sec.downstream in node_values
        }

    out = {
        "voltage": overlay(
            "voltage",
            _values(live, "node:", 4, "pu", worst_high=False) + _values(by_section(live), "section:", 4, "pu", False),
            worst + markers,
        ),
        "loading": overlay(
            "loading", _values(lines, "section:", 1, "%", True) + _values(trs, "", 1, "%", True), worst + markers
        ),
    }
    if base is not None:
        dv = {n: live[n] - base.node_vmin_pu[n] for n in live if base.node_vmin_pu.get(n, 0) > 0.05}
        dl = {s: lines[s] - base.section_loading_pct.get(s, 0.0) for s in lines}
        dt = {t: trs[t] - base.transformer_loading_pct.get(t, 0.0) for t in trs}
        out["delta_voltage"] = overlay(
            "delta_voltage",
            _values(dv, "node:", 4, "pu", worst_high=False) + _values(by_section(dv), "section:", 4, "pu", False),
            markers,
        )
        out["delta_loading"] = overlay(
            "delta_loading", _values(dl, "section:", 1, "pts", True) + _values(dt, "", 1, "pts", True), markers
        )
        for ov in (out["delta_voltage"], out["delta_loading"]):
            for v in ov["values"]:
                v["label"] = ("+" if v["value"] > 0 else "") + v["label"]
    return out


def custom(
    study_id: str, feeder: Feeder, name: str, level: float, values: list[dict[str, Any]], markers: list[dict[str, Any]]
) -> dict[str, Any]:
    """An overlay from study-specific values (hosting, placements, protection), ranked worst first."""
    legend = dict(LEGENDS[name])
    worse_high = legend.get("worse") == "high"
    ordered = sorted(
        values, key=lambda v: v["value"] if isinstance(v["value"], (int, float)) else 0, reverse=worse_high
    )
    for rank, v in enumerate(ordered, 1):
        v.setdefault("rank", rank)
    return {
        "study_id": study_id,
        "name": name,
        "feeder": feeder.code,
        "level": level,
        "legend": legend,
        "values": ordered,
        "markers": {"type": "FeatureCollection", "features": [m for m in markers if m]},
    }
