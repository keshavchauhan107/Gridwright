"""``capacitor_placement``: where and how big capacitor banks should be (docs/studies/capacitor-placement.md).

1. Every candidate node gets a trial bank of the smallest size; the loss reduction at peak ranks them.
2. Greedy: from the best ``shortlist`` nodes and every size, add the bank that lowers losses most without
   overvoltage at light load and without the head going leading below ``pf_target``. A bank that only fails at light
   load is proposed as switched (off at light load) when ``switched`` is ``auto``. Stop at ``max_banks`` or when the
   gain is under ``min_gain_pct`` of base losses.
3. One pass of local search: each chosen bank tries the other sizes and the other shortlisted nodes.

Every number comes from a real solve; the chosen set is also the recommendation, as ``add_capacitor`` edits.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from gridwright_study.config import load_defaults
from gridwright_study.core.engine import Engine, Snapshot
from gridwright_study.core.export import terminals
from gridwright_study.core.feeder import SQRT3, Feeder
from gridwright_study.core.overlay import marker


@dataclass
class Bank:
    node: str
    kvar: float
    switched: bool = False


def _vmin(s: Snapshot) -> float:
    return min((v for v in s.node_vmin_pu.values() if v > 0.05), default=0.0)


def _vmax(s: Snapshot) -> float:
    return max(s.node_vmax_pu.values(), default=0.0)


class _Circuit:
    """Banks live as Capacitor elements cap_0..cap_n; a bank is (re)placed by editing its bus and size."""

    def __init__(self, engine: Engine, feeder: Feeder) -> None:
        self.e, self.f = engine, feeder
        self.n = 0

    def _bus(self, node: str) -> tuple[str, str]:
        ph = self.f.node_phases[node]
        kv = self.f.node_kv_ln[node] * (SQRT3 if len(ph) > 1 else 1)
        return f"{self.e.names.bus(node)}{terminals(ph)}", f"{kv:.6g}"

    def ensure(self, count: int) -> None:
        while self.n < count:
            bus, kv = self._bus(self.f.head)
            self.e.command(f"New Capacitor.gs_cap{self.n} phases=3 bus1={bus} kvar=1 kV={kv} enabled=no")
            self.n += 1

    def apply(self, banks: list[Bank], light: bool) -> None:
        self.ensure(len(banks))
        for i in range(self.n):
            if i < len(banks) and not (light and banks[i].switched):
                bus, kv = self._bus(banks[i].node)
                ph = len(self.f.node_phases[banks[i].node])
                self.e.command(
                    f"Edit Capacitor.gs_cap{i} phases={ph} bus1={bus} kV={kv} kvar={banks[i].kvar:g} enabled=yes"
                )
            else:
                self.e.command(f"Edit Capacitor.gs_cap{i} enabled=no")


def run(feeder: Feeder, engine: Engine, options: dict[str, Any], limits: dict[str, float]) -> dict[str, Any]:
    d = load_defaults()["capacitor"]
    sizes = sorted(float(x) for x in options.get("bank_sizes_kvar") or d["bank_sizes_kvar"])
    max_banks = int(options.get("max_banks") or 3)
    levels = [float(x) for x in options.get("load_levels") or [1.0, 0.5]]
    peak, light = levels[0], (levels[1] if len(levels) > 1 else None)
    objective = options.get("objective") or "auto"
    switched_mode = options.get("switched", "auto")
    pf_target = float(options.get("pf_target") or 0.98)
    shortlist_n = int(options.get("shortlist") or 8)
    min_gain = float(options.get("min_gain_pct") or 0.5)
    vmax_lim = limits["vmax_pu"]

    mv = feeder.kvll / SQRT3
    if options.get("candidate_nodes") and options["candidate_nodes"] != "three_phase_only":
        cands = [
            str(n).removeprefix("node:")
            for n in options["candidate_nodes"]
            if str(n).removeprefix("node:") in feeder.energised
        ]
    else:
        cands = [
            n
            for n in feeder.order
            if n in feeder.energised
            and n != feeder.head
            and len(feeder.node_phases.get(n, ())) == 3
            and abs(feeder.node_kv_ln.get(n, mv) - mv) < 0.05 * mv
        ]
    limit = int(options.get("max_candidates") or 80)
    if len(cands) > limit:  # spread over the feeder, near the head to the far ends
        step = (len(cands) - 1) / (limit - 1)
        cands = list(dict.fromkeys(cands[round(i * step)] for i in range(limit)))
    circ = _Circuit(engine, feeder)
    base_peak = engine.solve(peak)
    base_light = engine.solve(light) if light is not None else None
    base_losses = base_peak.losses_kw
    if objective == "auto":  # a feeder below the voltage limit needs voltage first; otherwise losses lead
        objective = "voltage_then_losses" if _vmin(base_peak) < limits["vmin_pu"] else "losses_then_voltage"

    def score_of(sp: Snapshot) -> float:
        """Lower is better. Losses lead (voltage only breaks ties) unless the objective puts voltage first."""
        dloss = sp.losses_kw - base_losses
        dv = _vmin(sp) - _vmin(base_peak)
        if objective == "voltage_then_losses":
            return -dv * base_losses * 100 + dloss * 1e-3
        if objective == "losses_only":
            return dloss
        return dloss - dv * 1e-3 * base_losses

    def evaluate(banks: list[Bank], cutoff: float | None = None) -> tuple[float, Snapshot, Snapshot | None, str | None]:
        """(score, peak snapshot, light snapshot, reason it is not allowed). With ``cutoff``, a set whose peak score
        is not below it is returned as not allowed without the light-load solve (it cannot win anyway)."""
        circ.apply(banks, light=False)
        sp = engine.solve(peak)
        if cutoff is not None and score_of(sp) >= cutoff:
            return score_of(sp), sp, None, "not better"
        reason = None
        if not sp.converged:
            reason = "not converged"
        elif sp.source_kvar < 0 and sp.source_kw > 0:
            pf = sp.source_kw / math.hypot(sp.source_kw, sp.source_kvar)
            if pf < pf_target:
                reason = f"head leading (pf {pf:.3f})"
        if _vmax(sp) > max(vmax_lim, _vmax(base_peak)) + 1e-5:
            reason = reason or "overvoltage at peak"
        sl = None
        if light is not None:
            circ.apply(banks, light=True)
            sl = engine.solve(light)
            if _vmax(sl) > max(vmax_lim, _vmax(base_light)) + 1e-5:  # type: ignore[arg-type]
                reason = reason or "overvoltage at light load"
            elif sl.source_kvar < 0 and sl.source_kw > 0:
                pf = sl.source_kw / math.hypot(sl.source_kw, sl.source_kvar)
                if pf < pf_target:
                    reason = reason or f"head leading at light load (pf {pf:.3f})"
        return score_of(sp), sp, sl, reason

    # 1. ranking: each candidate alone with the smallest bank (peak only, fixed)
    ranking = []
    circ.ensure(1)
    for n in cands:
        circ.apply([Bank(n, sizes[0])], light=False)
        sp = engine.solve(peak)
        ranking.append(
            {
                "node": n,
                "kvar": sizes[0],
                "dloss_kw": sp.losses_kw - base_losses,
                "dvmin_pu": _vmin(sp) - _vmin(base_peak),
            }
        )
    if objective == "voltage_then_losses":
        ranking.sort(key=lambda r: (-r["dvmin_pu"], r["dloss_kw"]))
    else:
        ranking.sort(key=lambda r: (r["dloss_kw"], -r["dvmin_pu"]))
    shortlist = [r["node"] for r in ranking[:shortlist_n]]

    def allowed(banks: list[Bank], idx: int = -1, cutoff: float | None = None) -> tuple[float, list[Bank]] | None:
        """Score of a bank set, or None if not allowed. The bank at ``idx`` (the one being tried) may fall back to
        switched when it only fails at light load."""
        score, _, _, why = evaluate(banks, cutoff)
        if why and why != "not better":
            rejected[why.split(" (")[0]] = rejected.get(why.split(" (")[0], 0) + 1
        if why is None:
            return score, banks
        if light is not None and switched_mode in ("auto", True) and "light load" in why:
            k = idx % len(banks)
            sw = [Bank(b.node, b.kvar, True) if j == k else b for j, b in enumerate(banks)]
            score2, _, _, why2 = evaluate(sw, cutoff)
            if why2 is None:
                return score2, sw
        return None

    rejected: dict[str, int] = {}

    # 2. greedy
    chosen: list[Bank] = []
    best_score = 0.0
    steps = []
    while len(chosen) < max_banks:
        best: tuple[float, list[Bank]] | None = None
        for n in shortlist:
            if any(b.node == n for b in chosen):
                continue
            for kv in sizes:
                ok = allowed([*chosen, Bank(n, kv)], cutoff=best[0] if best else best_score)
                if ok and (best is None or ok[0] < best[0]):
                    best = ok
        if best is None or best_score - best[0] < min_gain / 100 * base_losses:
            break
        steps.append({"added": best[1][-1].__dict__, "score_gain": round(best_score - best[0], 3)})
        best_score, chosen = best

    # 3. local search: other sizes and other shortlisted nodes, one bank at a time
    improved = True
    passes = 0
    while improved and chosen and passes < 1:
        improved, passes = False, passes + 1
        for i in range(len(chosen)):
            for n in shortlist:
                if any(b.node == n for j, b in enumerate(chosen) if j != i):
                    continue
                for kv in sizes:
                    if n == chosen[i].node and kv == chosen[i].kvar:
                        continue
                    trial = [*chosen[:i], Bank(n, kv), *chosen[i + 1 :]]
                    ok = allowed(trial, i, cutoff=best_score)
                    if ok and ok[0] < best_score - 1e-6:
                        best_score, chosen, improved = ok[0], ok[1], True

    # final state and each bank's share (removing it from the set)
    _, sp, sl, _ = evaluate(chosen)
    final_peak, final_light = sp, sl
    banks_out = []
    for i, b in enumerate(chosen):
        without = [x for j, x in enumerate(chosen) if j != i]
        _, wp, _, _ = evaluate(without)
        banks_out.append(
            {
                "node": b.node,
                "kvar": b.kvar,
                "switched": b.switched,
                "dloss_kw": round(final_peak.losses_kw - wp.losses_kw, 3),
                "dvmin_pu": round(_vmin(final_peak) - _vmin(wp), 5),
            }
        )
    circ.apply(chosen, light=False)
    final_peak = engine.solve(peak)
    effect = {
        "losses_kw": round(final_peak.losses_kw - base_losses, 3),
        "losses_pct_of_base": round((final_peak.losses_kw - base_losses) / base_losses * 100, 2) if base_losses else 0,
        "min_voltage_pu": round(_vmin(final_peak) - _vmin(base_peak), 5),
        "source_kvar": round(final_peak.source_kvar - base_peak.source_kvar, 1),
    }
    summary = {
        "banks": len(chosen),
        "total_kvar": sum(b.kvar for b in chosen),
        "losses_before_kw": round(base_losses, 3),
        "losses_after_kw": round(final_peak.losses_kw, 3),
        "min_voltage_before_pu": round(_vmin(base_peak), 5),
        "min_voltage_after_pu": round(_vmin(final_peak), 5),
        "candidates": len(cands),
    }
    if not chosen:
        if rejected:
            top = max(rejected, key=rejected.__getitem__)
            pf = (
                base_peak.source_kw / math.hypot(base_peak.source_kw, base_peak.source_kvar)
                if base_peak.source_kw
                else 1
            )
            lead = " (the head is already leading" + f", pf {pf:.3f})" if base_peak.source_kvar < 0 else ""
            summary["no_bank_reason"] = f"every bank tried caused: {top}{lead}"
        else:
            summary["no_bank_reason"] = f"no bank reduced losses by {min_gain:g}% of base losses or more"
    if final_light is not None and base_light is not None:
        summary["max_voltage_light_before_pu"] = round(_vmax(base_light), 5)
        summary["max_voltage_light_after_pu"] = round(_vmax(final_light), 5)
    rows = []
    for b in banks_out:
        mk = marker(feeder, f"node:{b['node']}", "placement", "")
        rows.append(
            {
                "cells": [
                    b["node"],
                    b["kvar"],
                    "switched" if b["switched"] else "fixed",
                    round(b["dloss_kw"], 2),
                    round(b["dvmin_pu"], 4),
                ],
                "ref": f"node:{b['node']}",
                "lonlat": mk["geometry"]["coordinates"] if mk else None,
            }
        )
    for r in ranking[:10]:
        if any(b["node"] == r["node"] for b in banks_out):
            continue
        mk = marker(feeder, f"node:{r['node']}", "placement", "")
        rows.append(
            {
                "cells": [r["node"], r["kvar"], "candidate", round(r["dloss_kw"], 2), round(r["dvmin_pu"], 4)],
                "ref": f"node:{r['node']}",
                "lonlat": mk["geometry"]["coordinates"] if mk else None,
            }
        )
    edits = []
    for b in chosen:
        e: dict[str, Any] = {"op": "add_capacitor", "at": {"node": b.node}, "kvar": b.kvar}
        if b.switched:
            e["switched"] = {"on_pu": 0.98, "off_pu": 1.03}
        edits.append(e)
    recs = []
    if chosen:
        recs.append(
            {
                "title": f"Install {len(chosen)} capacitor bank{'s' if len(chosen) > 1 else ''} "
                f"({', '.join(f'{b.kvar:g} kvar at {b.node}' for b in chosen)})",
                "rank": 1,
                "effect": effect,
                "scenario": {"name": "Capacitor banks", "edits": edits},
            }
        )
    marks = [
        marker(feeder, f"node:{b.node}", "placement", f"{b.kvar:g} kvar{' (switched)' if b.switched else ''}")
        for b in chosen
    ]
    return {
        "summary": summary,
        "violations": [],
        "details": {
            "banks": banks_out,
            "ranking": [{k: (round(v, 5) if isinstance(v, float) else v) for k, v in r.items()} for r in ranking[:30]],
            "greedy_steps": steps,
            "sizes_kvar": sizes,
            "levels": levels,
            "objective": objective,
        },
        "table": {
            "title": "Capacitor banks (chosen first, then the next best candidates alone)",
            "columns": ["Node", "kvar", "Type", "Losses change (kW)", "Lowest voltage change (pu)"],
            "rows": rows,
        },
        "recommendations": recs,
        "overlays": {
            "placements": {
                "values": [{"id": f"node:{b.node}", "value": b.kvar, "label": f"{b.kvar:g} kvar"} for b in chosen],
                "markers": [m for m in marks if m],
            }
        },
        "final_peak": final_peak,
        "base_peak": base_peak,
        "peak": peak,
        "primary": "placements",
    }
