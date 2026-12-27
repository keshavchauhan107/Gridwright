"""``contingency_n1``: if one element trips, what loses supply, and can a tie switch restore it?

For each candidate outage (a section carrying a switching or protective device, most downstream load first) the
section's elements are opened and the feeder is solved at peak. Each normally-open switch of the feeder is then
closed in turn; the tie that restores the most load (fewest new limit violations as tie-break) is kept. Only ties
inside this feeder's network are known: a tie to another feeder that is not in the data cannot be tried.
"""

from __future__ import annotations

from typing import Any

from gridwright_study.core.engine import Engine, Snapshot
from gridwright_study.core.feeder import SWITCHING, Feeder
from gridwright_study.core.overlay import marker
from gridwright_study.core.violations import check, finding

WATCH = ("STUDY-PF-001", "STUDY-PF-003", "STUDY-PF-004")


def _lost_kw(snap: Snapshot, node_kw: dict[str, float]) -> float:
    return sum(node_kw.get(n, 0.0) for n in snap.dead_nodes)


def run(
    feeder: Feeder, engine: Engine, options: dict[str, Any], limits: dict[str, float], node_kw: dict[str, float]
) -> dict[str, Any]:
    level = float(options.get("load_level") or 1.0)
    names = engine.names
    by_section: dict[str, list[str]] = {}
    for full, ref in names.elements.items():
        if ref.section and ref.kind in ("conductor", "switch", "jumper", "transformer", "regulator"):
            by_section.setdefault(ref.section, []).append(full)

    base = engine.solve(level)
    base_keys = {(f["rule_id"], tuple(f["element_ids"])) for f in check(base, feeder, limits, level, node_kw)}

    # outage candidates: closed switching devices in service, ranked by the load they carry
    downstream_kw: dict[str, float] = {}
    for sid, sec in feeder.sections.items():
        if (
            sec.energised
            and sec.downstream
            and any(d["type"] in SWITCHING and d.get("state") != "open" for d in sec.devices)
        ):
            downstream_kw[sid] = sum(node_kw.get(n, 0.0) for n in feeder.downstream_nodes(sec.downstream))
    equivalent: dict[str, int] = {}
    if options.get("elements"):
        wanted = [str(x).removeprefix("section:") for x in options["elements"]]
        cands = [s for s in wanted if s in feeder.sections]
    else:
        min_kw = float(options.get("min_kw") or 0.0)
        ranked = [s for s, kw in sorted(downstream_kw.items(), key=lambda kv: -kv[1]) if kw >= min_kw and kw > 0]
        # switches in series on the trunk cut off the same loads: one outage stands for all of them (equal kW is not
        # enough: many transformers carry the same load)
        seen: dict[frozenset[str], str] = {}
        for sid in ranked:
            down = feeder.downstream_nodes(feeder.sections[sid].downstream or "")
            key = frozenset(n for n in down if node_kw.get(n, 0.0) > 0)
            if key in seen:
                equivalent[seen[key]] = equivalent.get(seen[key], 0) + 1
            else:
                seen[key] = sid
        cands = list(seen.values())[: int(options.get("max_contingencies") or 40)]
    ties = [
        d
        for d in feeder.devices.values()
        if d["type"] in SWITCHING and d.get("state") == "open" and feeder.sections[d["section_id"]].upstream is not None
    ]
    tie_elems = {d["id"]: [f for f, r in names.elements.items() if r.device == f"{d['type']}:{d['id']}"] for d in ties}

    tie_section = {d["id"]: feeder.sections[d["section_id"]] for d in ties}

    results, findings = [], []
    for sid in cands:
        elems = by_section.get(sid, [])
        if not elems:
            continue
        for el in elems:
            engine.command(f"Open {el} term=1")
        out = engine.solve(level)
        lost = _lost_kw(out, node_kw)
        best: dict[str, Any] = {"tie": None, "restored_kw": 0.0, "unserved_kw": lost, "problems": []}
        if lost > 0:
            # only a tie between a dead and a live node can bring load back (a substation has hundreds of open ties)
            dead, off = set(out.dead_nodes), set(out.dead_nodes) | set(out.off_nodes)
            for tid, tels in tie_elems.items():
                sec = tie_section[tid]
                ends = (sec.from_node, sec.to_node)
                if not tels or not any(n in dead for n in ends) or all(n in off for n in ends):
                    continue
                for el in tels:
                    engine.command(f"Close {el} term=1")
                snap = engine.solve(level)
                after = _lost_kw(snap, node_kw)
                new = [
                    f
                    for f in check(snap, feeder, limits, level, node_kw)
                    if f["rule_id"] in WATCH and (f["rule_id"], tuple(f["element_ids"])) not in base_keys
                ]
                restored = lost - after
                if restored > best["restored_kw"] + 1e-6 or (
                    restored > 0 and abs(restored - best["restored_kw"]) < 1e-6 and len(new) < len(best["problems"])
                ):
                    best = {"tie": tid, "restored_kw": restored, "unserved_kw": after, "problems": new}
                for el in tels:
                    engine.command(f"Open {el} term=1")
        for el in elems:
            engine.command(f"Close {el} term=1")
        results.append(
            {
                "section": sid,
                "lost_kw": round(lost, 1),
                "tie": best["tie"],
                "restored_kw": round(best["restored_kw"], 1),
                "unserved_kw": round(best["unserved_kw"], 1),
                "problems": [f["message"] for f in best["problems"][:5]],
                "problem_ids": sorted({i for f in best["problems"] for i in f["element_ids"]})[:20],
                "same_effect_outages": equivalent.get(sid, 0),
            }
        )
        if best["unserved_kw"] > 0.5:
            tie_txt = (
                f"tie {best['tie']} restores {best['restored_kw']:.0f} kW" if best["tie"] else "no tie can restore it"
            )
            findings.append(
                finding(
                    "STUDY-REL-001",
                    "warning",
                    "Load not restorable after an outage",
                    f"If section {sid} trips, {best['unserved_kw']:.0f} of {lost:.0f} kW stays without supply "
                    f"({tie_txt})",
                    feeder.code,
                    [f"section:{sid}"],
                    value=round(best["unserved_kw"], 1),
                    level=level,
                    suggestion="Add a tie to a neighbouring feeder or sectionalise the lateral",
                )
            )
        if best["tie"] and best["problems"]:
            findings.append(
                finding(
                    "STUDY-PF-003",
                    "warning",
                    "Backfeed overloads or drops voltage",
                    f"Restoring the outage of {sid} through {best['tie']}: "
                    + "; ".join(f["message"] for f in best["problems"][:3]),
                    feeder.code,
                    [f"section:{sid}", *[i for f in best["problems"][:5] for i in f["element_ids"]]],
                    level=level,
                    suggestion="Restore only part of the load, or reinforce the backfeed path",
                )
            )

    results.sort(key=lambda r: (-r["unserved_kw"], -r["lost_kw"]))
    rows = []
    for r in results:
        mk = marker(feeder, f"section:{r['section']}", "worst", "")
        rows.append(
            {
                "cells": [
                    r["section"],
                    r["lost_kw"],
                    r["tie"] or "none",
                    r["restored_kw"],
                    r["unserved_kw"],
                    len(r["problems"]),
                ],
                "ref": f"section:{r['section']}",
                "lonlat": mk["geometry"]["coordinates"] if mk else None,
            }
        )
    worst = results[0] if results else None
    summary = {
        "contingencies": len(results),
        "ties": len(ties),
        "with_unserved_load": sum(1 for r in results if r["unserved_kw"] > 0.5),
        "restorable": sum(1 for r in results if r["tie"] and r["unserved_kw"] <= 0.5),
        "worst_unserved_kw": worst["unserved_kw"] if worst else 0.0,
        "worst_outage": worst["section"] if worst else None,
    }
    marks = [
        marker(feeder, f"section:{r['section']}", "violation_new", f"{r['unserved_kw']:.0f} kW unserved")
        for r in results[:10]
        if r["unserved_kw"] > 0.5
    ]
    return {
        "summary": summary,
        "violations": findings,
        "details": {"contingencies": results, "ties": [d["id"] for d in ties], "load_level": level},
        "table": {
            "title": "Outages (most unserved load first)",
            "columns": ["Outage", "Lost (kW)", "Best tie", "Restored (kW)", "Unserved (kW)", "Problems"],
            "rows": rows,
        },
        "recommendations": [],
        "overlays": {
            "n1_unserved": {
                "values": [
                    {
                        "id": f"section:{r['section']}",
                        "value": r["unserved_kw"],
                        "label": f"{r['unserved_kw']:.0f} kW unserved if it trips",
                    }
                    for r in results
                ],
                "markers": [m for m in marks if m],
            }
        },
        "primary": "n1_unserved",
        "level": level,
    }
