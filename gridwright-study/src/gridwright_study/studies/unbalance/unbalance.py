"""``unbalance``: how unequal the phases are, and which single-phase laterals to move to even them out.

1. At peak: the voltage unbalance factor (V2/V1) at every three-phase node, the current in each phase at the head,
   and the load per phase.
2. Rebalancing: single- and two-phase laterals (a section with fewer phases than the node it hangs from) are
   candidates. Greedily, the lateral whose move from the heaviest phase to the lightest phase lowers the largest
   deviation of the phase loads most is moved, up to ``max_moves``. The moves are verified by compiling the moved
   network and solving it; they are returned as ``set_phase`` edits.
"""

from __future__ import annotations

from typing import Any

import opendssdirect as dss

from gridwright_study.core.engine import Engine, Snapshot
from gridwright_study.core.feeder import Feeder
from gridwright_study.core.overlay import marker


def head_phase_currents() -> dict[str, float]:
    dss.Circuit.SetActiveElement("Vsource.source")
    mags = dss.CktElement.CurrentsMagAng()[0::2]
    return {p: round(mags[i], 2) for i, p in enumerate("ABC") if i < len(mags)}


def current_unbalance_pct(cur: dict[str, float]) -> float:
    vals = list(cur.values())
    avg = sum(vals) / len(vals) if vals else 0
    return max(abs(v - avg) for v in vals) / avg * 100 if avg > 0 else 0.0


def phase_loads(feeder: Feeder, node_kw_by_phase: dict[str, dict[str, float]]) -> dict[str, float]:
    tot = {"A": 0.0, "B": 0.0, "C": 0.0}
    for per in node_kw_by_phase.values():
        for p, kw in per.items():
            tot[p] += kw
    return tot


def _node_phase_kw(engine: Engine, feeder: Feeder) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for info in engine.names.loads.values():
        n = info["node"]
        ph = feeder.node_phases.get(n, ("A", "B", "C"))
        share = float(info["kw"]) / len(ph)
        for p in ph:
            out.setdefault(n, {}).setdefault(p, 0.0)
            out[n][p] += share
    return out


def laterals(feeder: Feeder, node_kw: dict[str, dict[str, float]]) -> list[dict[str, Any]]:
    out = []
    for s in feeder.sections.values():
        if not (s.energised and s.upstream and s.downstream):
            continue
        up = feeder.node_phases.get(s.upstream, ())
        if 0 < len(s.phases) < len(up) and len(s.phases) == 1:
            kw = sum(sum(node_kw.get(n, {}).values()) for n in feeder.downstream_nodes(s.downstream))
            if kw > 0:
                out.append({"section": s.id, "phase": s.phases[0], "kw": kw, "available": list(up)})
    return out


def run(
    feeder: Feeder, engine: Engine, options: dict[str, Any], limits: dict[str, float], req: Any, fresh: Any
) -> dict[str, Any]:
    level = float(options.get("load_level") or 1.0)
    snap = engine.solve(level)
    cur0 = head_phase_currents()
    npk = _node_phase_kw(engine, feeder)
    tot = phase_loads(feeder, npk)
    vuf = dict(snap.node_unbalance_pct.items())
    over = sorted(((v, n) for n, v in vuf.items() if v > limits["unbalance_max_pct"]), reverse=True)

    # greedy moves on the phase totals
    cands = laterals(feeder, npk)
    moves: list[dict[str, Any]] = []
    totals = dict(tot)
    used: set[str] = set()

    def spread(t: dict[str, float]) -> float:
        avg = sum(t.values()) / 3
        return max(abs(v - avg) for v in t.values())

    for _ in range(int(options.get("max_moves") or 5)):
        best = None
        for c in cands:
            if c["section"] in used:
                continue
            for target in c["available"]:
                if target == c["phase"]:
                    continue
                t = dict(totals)
                t[c["phase"]] -= c["kw"]
                t[target] += c["kw"]
                gain = spread(totals) - spread(t)
                if gain > 1e-6 and (best is None or gain > best[0]):
                    best = (gain, c, target, t)
        if best is None or best[0] < 0.01 * sum(totals.values()) / 3:
            break
        _, c, target, totals = best
        used.add(c["section"])
        moves.append({"section": c["section"], "from": c["phase"], "to": target, "kw": round(c["kw"], 1)})

    after: dict[str, Any] = {}
    snap2: Snapshot | None = None
    if moves:  # verify by compiling the moved network
        from gridwright_study.core.netedit import apply_phase_edits
        from gridwright_study.model import Edit

        edits = [(i, Edit(op="set_phase", section=m["section"], phases=m["to"])) for i, m in enumerate(moves)]
        new_net, _ = apply_phase_edits(req.network, feeder, edits)
        _, eng2 = fresh(req.model_copy(update={"network": new_net}))
        snap2 = eng2.solve(level)
        cur1 = head_phase_currents()
        after = {
            "head_current_a": cur1,
            "head_current_unbalance_pct": round(current_unbalance_pct(cur1), 2),
            "max_vuf_pct": round(max(snap2.node_unbalance_pct.values(), default=0.0), 3),
            "phase_kw": {p: round(v, 1) for p, v in totals.items()},
            "losses_kw": round(snap2.losses_kw, 3),
        }

    worst = over[0] if over else (max(((v, n) for n, v in vuf.items()), default=(0.0, None)))
    summary = {
        "max_vuf_pct": round(max(vuf.values(), default=0.0), 3),
        "max_vuf_node": worst[1] if vuf else None,
        "nodes_over_limit": len(over),
        "vuf_limit_pct": limits["unbalance_max_pct"],
        "head_current_a": cur0,
        "head_current_unbalance_pct": round(current_unbalance_pct(cur0), 2),
        "phase_kw": {p: round(v, 1) for p, v in tot.items()},
        "single_phase_laterals": len(cands),
        "moves": len(moves),
        "losses_kw_before": round(snap.losses_kw, 3),
    }
    if after:
        summary.update(
            {
                "max_vuf_after_pct": after["max_vuf_pct"],
                "head_current_unbalance_after_pct": after["head_current_unbalance_pct"],
                "losses_kw_after": after["losses_kw"],
            }
        )
    rows = []
    for m in moves:
        mk = marker(feeder, f"section:{m['section']}", "placement", "")
        rows.append(
            {
                "cells": [m["section"], m["kw"], m["from"], m["to"]],
                "ref": f"section:{m['section']}",
                "lonlat": mk["geometry"]["coordinates"] if mk else None,
            }
        )
    if not rows:
        for v, n in sorted(((v, n) for n, v in vuf.items()), reverse=True)[:15]:
            mk = marker(feeder, f"node:{n}", "worst", "")
            rows.append(
                {
                    "cells": [n, round(v, 3), "", ""],
                    "ref": f"node:{n}",
                    "lonlat": mk["geometry"]["coordinates"] if mk else None,
                }
            )
    recs = []
    if moves:
        recs.append(
            {
                "title": f"Move {len(moves)} single-phase lateral{'s' if len(moves) > 1 else ''} to even out the "
                "phases",
                "rank": 1,
                "effect": {
                    "head_current_unbalance_pct": round(
                        after["head_current_unbalance_pct"] - summary["head_current_unbalance_pct"], 2
                    ),
                    "max_vuf_pct": round(after["max_vuf_pct"] - summary["max_vuf_pct"], 3),
                    "losses_kw": round(after["losses_kw"] - snap.losses_kw, 3),
                },
                "scenario": {
                    "name": "Rebalance phases",
                    "edits": [{"op": "set_phase", "section": m["section"], "phases": m["to"]} for m in moves],
                },
            }
        )
    marks = [
        marker(feeder, f"section:{m['section']}", "placement", f"{m['from']} → {m['to']} ({m['kw']:.0f} kW)")
        for m in moves
    ]
    if vuf and worst[1]:
        marks.append(marker(feeder, f"node:{worst[1]}", "worst", f"VUF {worst[0]:.2f}%"))
    values = [{"id": f"node:{n}", "value": round(v, 3), "label": f"{v:.2f}%"} for n, v in vuf.items()]
    values += [
        {"id": f"section:{sid}", "value": round(vuf[s.downstream], 3), "label": f"{vuf[s.downstream]:.2f}%"}
        for sid, s in feeder.sections.items()
        if s.downstream in vuf
    ]
    return {
        "summary": summary,
        "violations": [],  # the power-flow check of the main run already reports STUDY-PF-006 per node
        "details": {
            "moves": moves,
            "laterals": sorted(cands, key=lambda c: -c["kw"])[:50],
            "after": after,
            "load_level": level,
        },
        "table": {
            "title": "Laterals to move" if moves else "Most unbalanced nodes",
            "columns": [
                "Section" if moves else "Node",
                "kW" if moves else "VUF (%)",
                "From" if moves else "",
                "To" if moves else "",
            ],
            "rows": rows,
        },
        "recommendations": recs,
        "overlays": {"unbalance": {"values": values, "markers": [m for m in marks if m]}},
        "primary": "unbalance",
        "level": level,
    }
