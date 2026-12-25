"""``hosting_capacity``: how much PV a node can take before a limit binds.

For each candidate node a PV system is moved there and its size is found by bisection between 0 and ``max_kw``. A
size is acceptable when, at every load level, no limit is newly broken: highest voltage, line loading, transformer
loading (a limit that was already broken in the base case may not get worse), and optionally reverse flow at the
source. The binding limit is reported per node. Every number comes from a real solve.
"""

from __future__ import annotations

import statistics
from typing import Any

from gridwright_study.core.engine import Engine, Snapshot
from gridwright_study.core.export import terminals
from gridwright_study.core.feeder import SQRT3, Feeder
from gridwright_study.core.overlay import marker

LIMIT_NAMES = {
    "vmax": "highest voltage",
    "line_loading": "line loading",
    "transformer_loading": "transformer loading",
    "reverse_flow": "reverse flow",
}


def candidates(feeder: Feeder, options: dict[str, Any]) -> list[str]:
    if options.get("nodes"):
        nodes = [str(n).removeprefix("node:") for n in options["nodes"]]
        bad = [n for n in nodes if n not in feeder.node_phases]
        if bad:
            from gridwright_study.errors import UnknownId

            raise UnknownId(f"Unknown nodes {bad[:5]}", bad)
        return nodes
    mv = feeder.kvll / SQRT3
    pool = [
        n
        for n in feeder.order
        if n in feeder.energised
        and len(feeder.node_phases.get(n, ())) == 3
        and abs(feeder.node_kv_ln.get(n, mv) - mv) < 0.05 * mv
        and n != feeder.head
    ]
    k = int(options.get("max_nodes") or 20)
    if len(pool) <= k:
        return pool
    step = (len(pool) - 1) / (k - 1)
    picked = [pool[round(i * step)] for i in range(k)]  # spread from near the head to the far end
    return list(dict.fromkeys(picked))


# An element already beyond its limit without the PV only counts against the PV when the PV makes it clearly
# worse; otherwise a feeder with an overloaded transformer would host nothing anywhere because of rounding.
WORSE_PCT = 1.0  # percentage points of loading
WORSE_PU = 0.002


def _breaks(s: Snapshot, base: Snapshot, limits: dict[str, float], wanted: set[str]) -> str | None:
    if "vmax" in wanted:
        lim = limits["vmax_pu"]
        for n, v in s.node_vmax_pu.items():
            b = base.node_vmax_pu.get(n, 0.0)
            if v > lim and (b <= lim or v > b + WORSE_PU):
                return "vmax"
    if "line_loading" in wanted:
        lim = limits["line_loading_max_pct"]
        for sid, v in s.section_loading_pct.items():
            b = base.section_loading_pct.get(sid, 0.0)
            if v > lim and (b <= lim or v > b + WORSE_PCT):
                return "line_loading"
    if "transformer_loading" in wanted:
        lim = limits["transformer_loading_max_pct"]
        for t, v in s.transformer_loading_pct.items():
            b = base.transformer_loading_pct.get(t, 0.0)
            if v > lim and (b <= lim or v > b + WORSE_PCT):
                return "transformer_loading"
    if "reverse_flow" in wanted and s.source_kw < -0.5:
        return "reverse_flow"
    if not s.converged:
        return "not_converged"
    return None


def run(
    feeder: Feeder, engine: Engine, options: dict[str, Any], limits: dict[str, float], levels: list[float]
) -> dict[str, Any]:
    nodes = candidates(feeder, options)
    max_kw = float(options.get("max_kw") or 10_000)
    step_kw = float(options.get("step_kw") or (50 if max_kw > 1000 else 10))
    wanted = set(options.get("limits") or ["vmax", "line_loading", "transformer_loading"])
    base = {lv: engine.solve(lv) for lv in levels}
    if not all(b.converged for b in base.values()):
        reason = "the feeder does not converge without PV, so added PV cannot be judged; fix the base case first"
        return {
            "summary": {"nodes_tested": 0, "not_assessed_reason": reason},
            "violations": [],
            "details": {"nodes": [], "max_kw": max_kw, "step_kw": step_kw, "limits": sorted(wanted), "levels": levels},
            "table": {
                "title": "PV hosting capacity per node",
                "columns": ["Node", "Hosting (kW)", "Limit reached"],
                "rows": [],
            },
            "recommendations": [],
            "overlays": {"hosting_kw": {"values": [], "markers": []}},
            "primary": "hosting_kw",
        }
    first = nodes[0] if nodes else feeder.head
    ph = feeder.node_phases[first]
    kv = feeder.node_kv_ln[first] * SQRT3
    engine.command(
        f"New PVSystem.hc_probe phases=3 bus1={engine.names.bus(first)}{terminals(ph)} kV={kv:.6g} "
        f"kVA=1 Pmpp=1 irradiance=1 pf=1 %cutin=0.1 %cutout=0.1 conn=wye"
    )

    def test(kw: float) -> str | None:
        engine.command(f"Edit PVSystem.hc_probe Pmpp={kw:.6g} kVA={kw * 1.1:.6g}")
        for lv in levels:
            why = _breaks(engine.solve(lv), base[lv], limits, wanted)
            if why:
                return why
        return None

    results = []
    for n in nodes:
        if n not in feeder.energised:
            continue
        phases = feeder.node_phases[n]
        kv = feeder.node_kv_ln[n] * (SQRT3 if len(phases) > 1 else 1)
        engine.command(
            f"Edit PVSystem.hc_probe phases={len(phases)} "
            f"bus1={engine.names.bus(n)}{terminals(phases, neutral=len(phases) < 3)} kV={kv:.6g}"
        )
        why_hi = test(max_kw)
        if why_hi is None:
            results.append({"node": n, "hosting_kw": max_kw, "binding": None, "at_least": True})
            continue
        lo, hi, why = 0.0, max_kw, why_hi
        while hi - lo > step_kw:
            mid = (lo + hi) / 2
            w = test(mid)
            if w is None:
                lo = mid
            else:
                hi, why = mid, w
        results.append({"node": n, "hosting_kw": round(lo // step_kw * step_kw), "binding": why, "at_least": False})
    engine.command("Edit PVSystem.hc_probe enabled=no")

    results.sort(key=lambda r: r["hosting_kw"])
    values = [r["hosting_kw"] for r in results]
    summary: dict[str, Any] = {"nodes_tested": len(results)}
    if results:
        summary.update(
            min_hosting_kw=values[0],
            min_hosting_node=results[0]["node"],
            median_hosting_kw=round(statistics.median(values)),
            max_hosting_kw=values[-1],
            max_hosting_node=results[-1]["node"],
        )
        binds: dict[str, int] = {}
        for r in results:
            if r["binding"]:
                binds[r["binding"]] = binds.get(r["binding"], 0) + 1
        summary["binding_limits"] = binds
    rows = []
    for r in results:
        mk = marker(feeder, f"node:{r['node']}", "worst", "")
        rows.append(
            {
                "cells": [
                    r["node"],
                    f"{'>= ' if r['at_least'] else ''}{r['hosting_kw']:g}",
                    LIMIT_NAMES.get(r["binding"] or "", r["binding"] or "none within max_kw"),
                    feeder.node_label.get(r["node"]) or "",
                ],
                "ref": f"node:{r['node']}",
                "lonlat": mk["geometry"]["coordinates"] if mk else None,
            }
        )
    marks = []
    if results:
        marks.append(marker(feeder, f"node:{results[0]['node']}", "worst", f"lowest {results[0]['hosting_kw']:g} kW"))
        marks.append(
            marker(feeder, f"node:{results[-1]['node']}", "placement", f"highest {results[-1]['hosting_kw']:g} kW")
        )
    recs = []
    if results and results[-1]["hosting_kw"] > 0:
        best = results[-1]
        recs.append(
            {
                "title": f"Connect large PV at {best['node']} (hosts {best['hosting_kw']:g} kW)",
                "rank": 1,
                "effect": {"hosting_kw": best["hosting_kw"]},
                "scenario": {
                    "name": f"PV {best['hosting_kw']:g} kW at {best['node']}",
                    "edits": [{"op": "add_der", "kind": "pv", "kw": best["hosting_kw"], "at": {"node": best["node"]}}],
                },
            }
        )
    return {
        "summary": summary,
        "violations": [],
        "details": {"nodes": results, "max_kw": max_kw, "step_kw": step_kw, "limits": sorted(wanted), "levels": levels},
        "table": {
            "title": "PV hosting capacity per node (lowest first)",
            "columns": ["Node", "Hosting (kW)", "Limit reached", "Label"],
            "rows": rows,
        },
        "recommendations": recs,
        "overlays": {
            "hosting_kw": {
                "values": [
                    {"id": f"node:{r['node']}", "value": r["hosting_kw"], "label": f"{r['hosting_kw']:g} kW"}
                    for r in results
                ],
                "markers": [m for m in marks if m],
            }
        },
        "primary": "hosting_kw",
    }
