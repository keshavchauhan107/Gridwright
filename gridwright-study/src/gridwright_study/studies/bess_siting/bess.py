"""``bess_siting``: where batteries go, how many standard containers, and their 24-hour schedule.

Spec: docs/studies/bess-siting.md.

1. Day without batteries: 24 hourly solves give the head power P0[h].
2. Candidates: three-phase medium-voltage nodes (sampled). At the peak hour one container discharging at each
   candidate gives its effect on the head power; the ratio (head reduction / injection) captures loss savings. The
   best ``shortlist`` nodes go on.
3. Schedule: a mixed-integer linear program (HiGHS through PuLP) for each container count N = 1..max_containers:
   integer containers per site, charge/discharge per hour within N x kW, state of charge within
   [soc_min, soc_max] x kWh with round-trip efficiency, the same state of charge at the end of the day as at the
   start, at most ``daily_cycles_max`` full cycles, no export to the source; minimise the day's peak at the head.
   Without PuLP/HiGHS a greedy peak-shaving schedule at the best site is used instead.
4. Choice: the smallest N reaching ``target_peak_reduction_pct``; without a target, the smallest N after which one
   more container adds less than ``min_gain_pct`` (3 %) of the base peak.
5. Verification: the schedule is applied as fixed loads (negative = discharge) and the day is solved again; every
   reported number comes from these solves. New voltage or loading violations during the day are reported.
"""

from __future__ import annotations

import math
from typing import Any

from gridwright_study.config import load_defaults
from gridwright_study.core.engine import BATTERY_PREFIX, Engine, Snapshot
from gridwright_study.core.export import terminals
from gridwright_study.core.feeder import SQRT3, Feeder
from gridwright_study.core.overlay import marker
from gridwright_study.core.timeseries import load_shape, run_day
from gridwright_study.core.violations import check


def _container(options: dict[str, Any]) -> dict[str, float]:
    c = dict(load_defaults()["bess"]["container"])
    c.update({k: float(v) for k, v in (options.get("container") or {}).items()})
    return {k: float(v) for k, v in c.items()}


def _candidates(feeder: Feeder, options: dict[str, Any]) -> list[str]:
    if options.get("candidate_nodes") and options["candidate_nodes"] != "three_phase_only":
        return [
            str(n).removeprefix("node:")
            for n in options["candidate_nodes"]
            if str(n).removeprefix("node:") in feeder.energised
        ]
    mv = feeder.kvll / SQRT3
    pool = [
        n
        for n in feeder.order
        if n in feeder.energised
        and n != feeder.head
        and len(feeder.node_phases.get(n, ())) == 3
        and abs(feeder.node_kv_ln.get(n, mv) - mv) < 0.05 * mv
    ]
    k = int(options.get("max_candidates") or 30)
    if len(pool) > k:
        step = (len(pool) - 1) / (k - 1)
        pool = list(dict.fromkeys(pool[round(i * step)] for i in range(k)))
    return pool


class _Batteries:
    """One fixed load per site (``gs_bess<i>``): kW > 0 charges, kW < 0 discharges; loadmult does not scale it."""

    def __init__(self, engine: Engine, feeder: Feeder) -> None:
        self.e, self.f = engine, feeder
        self.created = 0  # battery elements that exist in the circuit
        self.active = 0  # of which in use

    def place(self, nodes: list[str]) -> None:
        for i, n in enumerate(nodes):
            ph = self.f.node_phases[n]
            kv = self.f.node_kv_ln[n] * (SQRT3 if len(ph) > 1 else 1)
            bus = f"{self.e.names.bus(n)}{terminals(ph, neutral=len(ph) < 3)}"
            name = f"{BATTERY_PREFIX}{i}"
            if i < self.created:
                self.e.command(f"Edit Load.{name} phases={len(ph)} bus1={bus} kV={kv:.6g} kW=0 enabled=yes")
            else:
                self.e.command(
                    f"New Load.{name} phases={len(ph)} bus1={bus} conn=wye kV={kv:.6g} kW=0 kvar=0 "
                    f"model=1 status=fixed vminpu=0.7 vmaxpu=1.3"
                )
        for i in range(len(nodes), self.created):
            self.e.command(f"Edit Load.{BATTERY_PREFIX}{i} kW=0 enabled=no")
        self.created = max(self.created, len(nodes))
        self.active = len(nodes)

    def set(self, kw_net: list[float]) -> None:
        """Net battery power per placed site: + discharge (injection), - charge."""
        for i in range(self.active):
            self.e.command(f"Edit Load.{BATTERY_PREFIX}{i} kW={-kw_net[i]:.6g}")


def _milp(
    p0: list[float],
    sites: list[str],
    ratio: dict[str, float],
    n_total: int,
    c: dict[str, float],
    per_site_max: int,
    cycles: float,
    export_ok: bool,
) -> dict[str, Any] | None:
    try:
        import pulp
    except ImportError:
        return None
    if "HiGHS" not in pulp.listSolvers(onlyAvailable=True):
        return None
    hours = range(24)
    eta = math.sqrt(max(min(c["eff_roundtrip"], 1.0), 0.01))
    m = pulp.LpProblem("bess", pulp.LpMinimize)
    # PuLP 4 creates variables on the problem; older versions with LpVariable(...)
    var = m.add_variable if hasattr(m, "add_variable") else (lambda *args, **kw: pulp.LpVariable(*args, **kw))
    n = {s: var(f"n_{i}", 0, per_site_max, cat="Integer") for i, s in enumerate(sites)}
    dis = {(s, h): var(f"d_{i}_{h}", 0) for i, s in enumerate(sites) for h in hours}
    chg = {(s, h): var(f"c_{i}_{h}", 0) for i, s in enumerate(sites) for h in hours}
    soc = {(s, h): var(f"s_{i}_{h}", 0) for i, s in enumerate(sites) for h in range(25)}
    peak = var("peak")
    m += peak + 1e-4 * pulp.lpSum(dis.values()) + 1e-4 * pulp.lpSum(chg.values())
    m += pulp.lpSum(n.values()) == n_total
    for s in sites:
        for h in hours:
            m += dis[s, h] <= c["kw"] * n[s]
            m += chg[s, h] <= c["kw"] * n[s]
            m += soc[s, h + 1] == soc[s, h] + eta * chg[s, h] - dis[s, h] * (1 / eta)
        for h in range(25):
            m += soc[s, h] >= c["soc_min"] * c["kwh"] * n[s]
            m += soc[s, h] <= c["soc_max"] * c["kwh"] * n[s]
        m += (
            soc[s, 24] - soc[s, 0] == 0
        )  # same charge at the end of the day (var == var is a Python comparison in PuLP 4)
        m += pulp.lpSum(dis[s, h] for h in hours) <= cycles * (c["soc_max"] - c["soc_min"]) * c["kwh"] * n[s]
    for h in hours:
        net = p0[h] - pulp.lpSum(ratio[s] * (dis[s, h] - chg[s, h]) for s in sites)
        m += peak >= net
        if not export_ok:
            m += net >= 0
    status = m.solve(pulp.HiGHS(msg=False, timeLimit=60))
    # PuLP 4 returns solve statistics with a status enum; older versions return the status code (1 = optimal)
    code = getattr(status, "status", status)
    if int(code) != 1:
        return None
    out = {"peak": pulp.value(peak), "sites": {}}
    for s in sites:
        k = round(pulp.value(n[s]) or 0)
        if k <= 0:
            continue
        out["sites"][s] = {
            "containers": k,
            "net_kw": [round((pulp.value(dis[s, h]) or 0) - (pulp.value(chg[s, h]) or 0), 3) for h in hours],
            "soc_kwh": [round(pulp.value(soc[s, h]) or 0, 3) for h in range(25)],
        }
    return out


def _greedy(p0: list[float], site: str, n_total: int, c: dict[str, float], cycles: float) -> dict[str, Any]:
    """All containers at one site: discharge on the highest hours down to a common level, recharge on the lowest."""
    eta = math.sqrt(max(min(c["eff_roundtrip"], 1.0), 0.01))
    power = c["kw"] * n_total
    usable = (c["soc_max"] - c["soc_min"]) * c["kwh"] * n_total * min(cycles, 1.0)
    lo, hi = min(p0), max(p0)
    for _ in range(60):  # the shaving level T where the energy above T equals what the battery can deliver
        t = (lo + hi) / 2
        need = sum(min(max(0.0, p - t), power) for p in p0) / eta
        lo, hi = (t, hi) if need > usable else (lo, t)
    t = hi
    dis = [min(max(0.0, p - t), power) for p in p0]
    energy = sum(dis) / eta / eta  # to put back in
    chg = [0.0] * 24
    for h in sorted(range(24), key=lambda h: p0[h]):
        if energy <= 1e-6:
            break
        if dis[h] > 0:
            continue
        room = min(power, max(0.0, t - p0[h]))
        take = min(room, energy)
        chg[h], energy = take, energy - take
    net = [dis[h] - chg[h] for h in range(24)]
    soc = [c["soc_max"] * c["kwh"] * n_total]
    for h in range(24):
        soc.append(soc[-1] + eta * chg[h] - dis[h] / eta)
    return {
        "peak": max(p0[h] - net[h] for h in range(24)),
        "sites": {
            site: {"containers": n_total, "net_kw": [round(x, 3) for x in net], "soc_kwh": [round(x, 3) for x in soc]}
        },
    }


def run(
    feeder: Feeder,
    engine: Engine,
    options: dict[str, Any],
    limits: dict[str, float],
    profiles: dict[str, list[float]] | None,
    node_kw: dict[str, float],
) -> dict[str, Any]:
    c = _container(options)
    max_n = int(options.get("max_containers") or 4)
    per_site = int(options.get("max_per_site") or max_n)
    cycles = float((options.get("constraints") or {}).get("daily_cycles_max") or options.get("daily_cycles_max") or 1)
    export_ok = bool(options.get("allow_export", False))
    target = options.get("target_peak_reduction_pct")
    min_gain = float(options.get("min_gain_pct") or 3.0)
    shape = load_shape(feeder, options, profiles)

    # 1. the day without batteries
    base = run_day(engine, shape)
    p0 = [s.source_kw for s in base]
    h_peak = max(range(24), key=lambda h: p0[h])
    base_peak = p0[h_peak]

    # 2. candidates: effect of one container discharging at the peak hour
    cands = _candidates(feeder, options)
    bat = _Batteries(engine, feeder)
    ranking = []
    for n in cands:
        bat.place([n])
        bat.set([c["kw"]])
        s = engine.solve(shape[h_peak], hour=h_peak)
        ratio = (base_peak - s.source_kw) / c["kw"]
        vmin = min((v for v in s.node_vmin_pu.values() if v > 0.05), default=0.0)
        ranking.append({"node": n, "ratio": round(ratio, 4), "vmin_pu": round(vmin, 5)})
    bat.set([0.0])
    ranking.sort(key=lambda r: (-r["ratio"], -r["vmin_pu"]))
    shortlist = [r["node"] for r in ranking[: int(options.get("shortlist") or 6)]]
    ratio = {r["node"]: r["ratio"] for r in ranking}

    # 3. schedule for each container count
    per_count, plans, solver = [], {}, "highs-milp"
    for n_total in range(1, max_n + 1):
        plan = _milp(p0, shortlist, ratio, n_total, c, per_site, cycles, export_ok) if shortlist else None
        if plan is None:
            solver = "greedy"
            plan = _greedy(p0, shortlist[0] if shortlist else feeder.head, n_total, c, cycles)
        plans[n_total] = plan
        per_count.append(
            {
                "containers": n_total,
                "peak_after_kw": round(plan["peak"], 1),
                "reduction_pct": round((base_peak - plan["peak"]) / base_peak * 100, 2) if base_peak else 0,
            }
        )

    # 4. how many containers
    chosen_n = max_n
    if target is not None:
        meet = [p["containers"] for p in per_count if p["reduction_pct"] >= float(target)]
        chosen_n = meet[0] if meet else max_n
    else:
        for i in range(len(per_count) - 1):
            gain = per_count[i]["peak_after_kw"] - per_count[i + 1]["peak_after_kw"]
            if gain < min_gain / 100 * base_peak:
                chosen_n = per_count[i]["containers"]
                break
    plan = plans[chosen_n]

    # 5. verification with real solves
    sites = list(plan["sites"])
    bat.place(sites)
    hours_new_violations: list[int] = []
    after: list[Snapshot] = []
    base_keys = [
        {(f["rule_id"], tuple(f["element_ids"])) for f in check(base[h], feeder, limits, shape[h], node_kw)}
        for h in range(24)
    ]
    new_findings: list[dict[str, Any]] = []
    for h in range(24):
        bat.set([plan["sites"][s]["net_kw"][h] for s in sites])
        snap = engine.solve(shape[h], hour=h)
        after.append(snap)
        new = [
            f
            for f in check(snap, feeder, limits, shape[h], node_kw)
            if (f["rule_id"], tuple(f["element_ids"])) not in base_keys[h]
        ]
        if new:
            hours_new_violations.append(h)
            for f in new[:5]:
                f["message"] += f" at {h:02d}:00 with the batteries"
            new_findings += new[:5]
    head_after = [s.source_kw for s in after]
    peak_after = max(head_after)
    losses_before = sum(s.losses_kw for s in base)
    losses_after = sum(s.losses_kw for s in after)
    vmin_b = min(min((v for v in s.node_vmin_pu.values() if v > 0.05), default=1) for s in base)
    vmin_a = min(min((v for v in s.node_vmin_pu.values() if v > 0.05), default=1) for s in after)
    summary = {
        "containers": chosen_n,
        "sites": len(sites),
        "container_kw": c["kw"],
        "container_kwh": c["kwh"],
        "peak_before_kw": round(base_peak, 1),
        "peak_after_kw": round(peak_after, 1),
        "peak_reduction_kw": round(base_peak - peak_after, 1),
        "peak_reduction_pct": round((base_peak - peak_after) / base_peak * 100, 2) if base_peak else 0,
        "peak_hour_before": h_peak,
        "peak_hour_after": max(range(24), key=lambda h: head_after[h]),
        "energy_losses_before_kwh": round(losses_before, 1),
        "energy_losses_after_kwh": round(losses_after, 1),
        "min_voltage_before_pu": round(vmin_b, 5),
        "min_voltage_after_pu": round(vmin_a, 5),
        "hours_with_new_violations": len(hours_new_violations),
        "solver": solver,
    }
    if target is not None:
        summary["target_peak_reduction_pct"] = float(target)
        summary["target_met"] = summary["peak_reduction_pct"] >= float(target) - 1e-6

    site_rows, recs_edits = [], []
    for s in sites:
        sp = plan["sites"][s]
        k = sp["containers"]
        dis_h = [h for h in range(24) if sp["net_kw"][h] > 1e-3]
        chg_h = [h for h in range(24) if sp["net_kw"][h] < -1e-3]
        mk = marker(feeder, f"node:{s}", "placement", "")
        site_rows.append(
            {
                "cells": [s, k, k * c["kw"], k * c["kwh"], _hours(dis_h), _hours(chg_h)],
                "ref": f"node:{s}",
                "lonlat": mk["geometry"]["coordinates"] if mk else None,
            }
        )
        recs_edits.append(
            {
                "op": "add_der",
                "kind": "bess",
                "kw": k * c["kw"],
                "kwh": k * c["kwh"],
                "at": {"node": s},
                "schedule": sp["net_kw"],
            }
        )
    recs = (
        [
            {
                "title": f"Install {chosen_n} container{'s' if chosen_n > 1 else ''} "
                f"({chosen_n * c['kw']:g} kW / {chosen_n * c['kwh']:g} kWh) "
                f"at {len(sites)} site{'s' if len(sites) > 1 else ''}",
                "rank": 1,
                "effect": {
                    "peak_kw": round(peak_after - base_peak, 1),
                    "peak_pct": -summary["peak_reduction_pct"],
                    "losses_kwh": round(losses_after - losses_before, 1),
                },
                "scenario": {"name": "BESS", "edits": recs_edits},
            }
        ]
        if sites
        else []
    )
    marks = [
        marker(
            feeder, f"node:{s}", "placement", f"{plan['sites'][s]['containers']} x {c['kw']:g} kW / {c['kwh']:g} kWh"
        )
        for s in sites
    ]
    return {
        "summary": summary,
        "violations": new_findings,
        "details": {
            "per_count": per_count,
            "ranking": ranking[:20],
            "shape": shape,
            "container": c,
            "sites": [{"node": s, **plan["sites"][s]} for s in sites],
            "hourly": [
                {
                    "hour": h,
                    "head_before_kw": round(p0[h], 1),
                    "head_after_kw": round(head_after[h], 1),
                    "battery_kw": round(sum(plan["sites"][s]["net_kw"][h] for s in sites), 1),
                    "soc_pct": round(
                        sum(plan["sites"][s]["soc_kwh"][h + 1] for s in sites)
                        / max(1e-9, sum(plan["sites"][s]["containers"] for s in sites) * c["kwh"])
                        * 100,
                        1,
                    ),
                }
                for h in range(24)
            ],
            "hours_with_new_violations": hours_new_violations,
        },
        "table": {
            "title": "Battery sites",
            "columns": ["Node", "Containers", "kW", "kWh", "Discharge", "Charge"],
            "rows": site_rows,
        },
        "recommendations": recs,
        "overlays": {
            "placements": {
                "values": [
                    {
                        "id": f"node:{s}",
                        "value": plan["sites"][s]["containers"] * c["kwh"],
                        "label": f"{plan['sites'][s]['containers'] * c['kwh']:g} kWh",
                    }
                    for s in sites
                ],
                "markers": [m for m in marks if m],
            }
        },
        "primary": "placements",
        "level": shape[h_peak],
        "peak_snaps": (base[h_peak], after[h_peak]),
    }


def _hours(hs: list[int]) -> str:
    """[17, 18, 19, 2, 3] -> '02-04, 17-20' (end exclusive)."""
    if not hs:
        return "-"
    hs = sorted(hs)
    out, start, prev = [], hs[0], hs[0]
    for h in hs[1:]:
        if h != prev + 1:
            out.append(f"{start:02d}-{prev + 1:02d}")
            start = h
        prev = h
    out.append(f"{start:02d}-{prev + 1:02d}")
    return ", ".join(out)
