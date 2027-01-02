"""``microgrid_island``: can the part of the feeder below a boundary run on its own DER when the grid is lost?

1. **Island.** ``options.boundary`` is a section id, a node id (the section feeding it) or a device uid / id (its
   section; a switching device is opened itself, otherwise the section's first element). The island is every
   energised node downstream of it. DER in the island: PVSystem, Storage and Generator elements of the circuit,
   which includes the scenario's ``add_der`` edits (applied by the runner before this study).
2. **Hourly balance over a day.** Island load per hour (the day's load shape; loads with their own profile follow
   it), PV at the clear-day irradiance shape x ``pv_factor``, generators dispatchable up to their rating, batteries
   pooled. For an outage of ``duration_h`` (default 24 h) starting at each hour (or ``start_hour``), the battery
   starts at ``initial_soc`` and is simulated hour by hour: power shortfall (deficit above the battery's kW) and
   energy shortfall (stored energy down to ``soc_min``) are unserved energy. The battery energy and power that
   would carry the worst start are reported (``battery_kwh_needed`` nameplate, ``battery_kw_needed``).
3. **Island power flow** at the hour of highest net demand: the boundary is opened, the grid-forming unit (the
   largest battery, else the largest generator; ``options.grid_forming`` names one) is replaced by a stiff voltage
   source at its bus (``vset_pu``) that supplies the balance; other batteries share the deficit pro rata. Reported:
   island voltages, section and transformer loading, the grid-forming unit's kW / kVA against its rating, island
   losses (which also scale the hourly balance). Steady state at nominal frequency only: frequency response,
   protection in island mode and stability are not assessed.

The island **holds** when the flow converges, voltages and loading are within limits, the grid-forming unit is
within its kVA rating and the worst start has no unserved energy. Otherwise a battery sized for the shortfall is
recommended (``add_der`` at the grid-forming unit's node, or the island's first node).
"""

from __future__ import annotations

import math
from typing import Any

import opendssdirect as dss

from gridwright_study.config import load_defaults
from gridwright_study.core.engine import BATTERY_PREFIX, Engine
from gridwright_study.core.export import terminals
from gridwright_study.core.feeder import SQRT3, SWITCHING, Feeder
from gridwright_study.core.overlay import marker
from gridwright_study.core.timeseries import load_shape
from gridwright_study.errors import InvalidRequest, UnknownId

DEFAULTS: dict[str, Any] = {
    "duration_h": 24,  # outage to ride through (a full day covers the night)
    "initial_soc": None,  # None: bess.container.soc_max
    "pv_factor": 1.0,  # x the clear-day irradiance shape (0.5 = an overcast day)
    "vset_pu": 1.0,  # voltage set point of the grid-forming unit
    "loss_pct_if_unsolved": 3.0,  # island losses when the island power flow cannot be run
    "generator_kva_over_kw": 1.25,  # generator kVA when the element has none (pf 0.8)
    # a grid-forming unit behind a delta-wye transformer leaves the island's MV ungrounded: a wye-grounded / delta
    # grounding bank is assumed at the island's first node (zero-sequence path only); kVA = island peak, at least
    "grounding_bank": {"min_kva": 100.0, "x_pct": 4.0, "r_pct": 0.5},
}
CLASS_KIND = {"pvsystem": "pv", "storage": "bess", "generator": "generator"}
OUTSIDE = 0.85  # overlay value of elements outside the island (grey in the legend)
# legend for core.overlay.LEGENDS["island"]: island voltage; OUTSIDE (and below 0.9) is grey
LEGEND: dict[str, Any] = {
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


def settings() -> dict[str, Any]:
    return {**DEFAULTS, **(load_defaults().get("microgrid") or {})}


def _prop(full: str, name: str) -> float:
    dss.Text.Command(f"? {full}.{name}")
    try:
        return float(dss.Text.Result())
    except ValueError:
        return 0.0


def circuit_der(engine: Engine) -> list[dict[str, Any]]:
    """DER in the compiled circuit (network and scenario): element, kind (pv | bess | generator), node, kW, kVA,
    kWh. Batteries modelled as fixed loads (``gs_bess``, BESS siting) are not included."""
    out: list[dict[str, Any]] = []
    for cls, prefix in (("PVsystems", "pvsystem"), ("Storages", "storage"), ("Generators", "generator")):
        api = getattr(dss, cls)
        if not api.Count():
            continue
        for nm in api.AllNames():
            full = f"{prefix}.{nm.lower()}"
            dss.Circuit.SetActiveElement(full)
            if not dss.CktElement.Enabled():
                continue
            bus = dss.CktElement.BusNames()[0].split(".", 1)[0].lower()
            kind = CLASS_KIND[prefix]
            kw = _prop(full, {"pv": "pmpp", "bess": "kwrated", "generator": "kw"}[kind])
            kva = _prop(full, "kva")
            out.append(
                {
                    "element": full,
                    "kind": kind,
                    "node": engine.node_of(bus),
                    "kw": kw,
                    "kva": kva or (kw * settings()["generator_kva_over_kw"] if kind == "generator" else kw),
                    "kwh": _prop(full, "kwhrated") if kind == "bess" else 0.0,
                }
            )
    return out


def resolve_boundary(feeder: Feeder, engine: Engine, value: Any) -> tuple[str, list[str], str]:
    """(section id, DSS elements to open, label) of the point where the island separates."""
    v = str(value or "").strip()
    if not v:
        raise InvalidRequest("microgrid_island needs options.boundary: a section id, node id or device uid")
    names = engine.names
    sid = None
    opened: list[str] = []
    label = v
    if v.removeprefix("section:") in feeder.sections and not v.startswith("node:"):
        sid = v.removeprefix("section:")
        label = f"section {sid}"
    elif v.removeprefix("node:") in feeder.node_phases and not v.startswith("section:"):
        node = v.removeprefix("node:")
        sid = next((s.id for s in feeder.sections.values() if s.downstream == node and s.upstream), None)
        if sid is None:
            raise InvalidRequest(f"Node {node} is the feeder head; the island boundary must be below it")
        label = f"the section feeding {node} ({sid})"
    else:
        dev = feeder.device(v)  # uid "fuse:F3" or a bare id (a non-conductor first when ids are shared)
        if dev is None:
            raise UnknownId(f"Unknown island boundary {v!r} (not a section, node or device)", [v])
        sid = dev["section_id"]
        label = f"{dev['type']} {dev['id']}"
        if dev["type"] in SWITCHING:
            uid = f"{dev['type']}:{dev['id']}"
            opened = [full for full, ref in names.elements.items() if ref.device == uid and full.startswith("line.")]
    if not opened:
        head = names.section_head.get(sid)
        if head is None:
            raise InvalidRequest(f"Section {sid} has no modelled element to open")
        opened = [head]
    return sid, opened, label


def _island_loads(engine: Engine, nodes: set[str]) -> dict[str, float]:
    out = {}
    for name, info in engine.names.loads.items():
        if info.get("node") in nodes and not name.startswith(BATTERY_PREFIX):
            dss.Loads.Name(name)
            out[name] = dss.Loads.kW()
    return out


def _simulate(
    load: list[float],
    pv: list[float],
    gen_kw: float,
    bess_kw: float,
    cap: float,
    e0: float,
    eff: float,
    start: int,
    duration: int,
    formed: bool = True,
) -> dict[str, Any]:
    """Hour-by-hour island balance from ``start``; ``cap``/``e0`` usable kWh (above soc_min), ``eff`` one-way.

    An hour whose deficit (after PV and generators) exceeds what the battery can give in power or stored energy
    trips the island: all of that hour's demand is unserved (a grid-forming unit cannot serve part of the load).
    Surplus PV recharges the battery. Without a grid-forming unit (``formed`` false) nothing is served."""
    soc, unserved, served_h, rows = e0, 0.0, 0, []
    min_soc = e0
    for t in range(duration):
        h = (start + t) % 24
        after_pv = load[h] - pv[h]
        gen = min(gen_kw, max(0.0, after_pv))
        deficit = after_pv - gen
        batt, short = 0.0, 0.0
        if not formed:
            short, gen = load[h], 0.0
        elif deficit > 1e-9:
            if deficit > bess_kw + 1e-9 or deficit / eff > soc + 1e-9:
                short, gen = load[h], 0.0  # the island trips for the hour
            else:
                batt = deficit
                soc -= deficit / eff
        elif deficit < 0:
            stored = min(min(-deficit, bess_kw) * eff, cap - soc)
            soc += stored
            batt = -stored / eff if eff else 0.0
        unserved += short
        served_h += short < 1e-6
        min_soc = min(min_soc, soc)
        rows.append(
            {
                "hour": h,
                "load_kw": round(load[h], 1),
                "pv_kw": round(pv[h], 1),
                "generator_kw": round(gen, 1),
                "battery_kw": round(batt, 1),
                "stored_kwh": round(soc, 1),
                "unserved_kw": round(short, 1),
            }
        )
    return {
        "start": start,
        "unserved_kwh": unserved,
        "hours_supplied": served_h,
        "min_stored_kwh": min_soc,
        "rows": rows,
    }


def _needed(load: list[float], pv: list[float], gen_kw: float, eff: float, duration: int) -> tuple[float, float]:
    """Usable battery kWh and kW that carry the worst start with nothing unserved (battery starting full)."""
    kw = max((max(0.0, load[h] - pv[h] - gen_kw) for h in range(24)), default=0.0)
    kwh = 0.0
    for start in range(24):
        e, low = 0.0, 0.0
        for t in range(duration):
            h = (start + t) % 24
            net = load[h] - pv[h] - min(gen_kw, max(0.0, load[h] - pv[h]))
            e = min(0.0, e - net / eff) if net > 0 else min(0.0, e - net * eff)
            low = min(low, e)
        kwh = max(kwh, -low)
    return kwh, kw


def _round_up(x: float, step: float) -> float:
    return float(math.ceil(x / step) * step) if x > 0 else 0.0


def run(
    feeder: Feeder,
    engine: Engine,
    options: dict[str, Any],
    limits: dict[str, float],
    profiles: dict[str, list[float]] | None,
) -> dict[str, Any]:
    cfg = settings()
    defaults = load_defaults()
    bc = defaults["bess"]["container"]
    sid, opened, label = resolve_boundary(feeder, engine, options.get("boundary"))
    root = feeder.sections[sid].downstream or ""
    island = feeder.downstream_nodes(root) & feeder.energised
    if not island:
        raise InvalidRequest(f"Nothing energised below {label}")
    der = [d for d in circuit_der(engine) if d["node"] in island]
    loads = _island_loads(engine, island)
    shape = load_shape(feeder, options, profiles)
    pv_factor = float(options["pv_factor"]) if options.get("pv_factor") is not None else float(cfg["pv_factor"])
    irr = [float(x) * pv_factor for x in defaults["pv"]["irradiance_daily"]]
    pv_kw = sum(d["kw"] for d in der if d["kind"] == "pv")
    bess = [d for d in der if d["kind"] == "bess"]
    gens = [d for d in der if d["kind"] == "generator"]
    bess_kw, bess_kwh = sum(d["kw"] for d in bess), sum(d["kwh"] for d in bess)
    gen_kw = sum(d["kw"] for d in gens)
    if pv_kw > 0 and options.get("pv_factor") is None:
        feeder.assume(
            "feeder",
            "pv_island_day",
            {"shape": "pv.irradiance_daily", "factor": pv_factor},
            "pv.irradiance_daily",
            "PV production during the outage is not known; a clear day was used",
        )
    load_h = [
        sum(
            kw * (engine.load_profiles[n][h % len(engine.load_profiles[n])] if n in engine.load_profiles else shape[h])
            for n, kw in loads.items()
        )
        for h in range(24)
    ]
    pv_h = [pv_kw * irr[h] for h in range(24)]
    worst_h = max(range(24), key=lambda h: (load_h[h] - pv_h[h], h))

    # grid-forming unit: named, else the largest battery, else the largest generator
    want = str(options.get("grid_forming") or "").lower()
    formers = [d for d in der if d["kind"] in ("bess", "generator")]
    gf = next((d for d in formers if want and (d["element"] == want or d["element"].endswith(f".{want}"))), None)
    if gf is None and formers:
        gf = max(formers, key=lambda d: (d["kind"] == "bess", d["kw"], d["element"]))
    reasons: list[str] = []
    flow: dict[str, Any] = {"solved": False}
    if gf is None:
        reasons.append("no grid-forming source in the island (PV inverters follow the grid and trip without it)")
    else:
        flow = _island_flow(feeder, engine, opened, island, der, gf, load_h, pv_h, irr, shape, worst_h, cfg, options)
        if not flow["solved"]:
            reasons.append("the island power flow does not converge")
    if flow["solved"]:
        loss_frac = max(0.0, flow["losses_kw"]) / load_h[worst_h] if load_h[worst_h] > 0 else 0.0
    else:
        loss_frac = float(cfg["loss_pct_if_unsolved"]) / 100
        if gf is not None:
            feeder.assume(
                "island",
                "losses_pct",
                cfg["loss_pct_if_unsolved"],
                "microgrid.loss_pct_if_unsolved",
                "the island power flow did not solve; typical losses were added to the island load",
            )
    demand = [x * (1 + loss_frac) for x in load_h]

    duration = int(options.get("duration_h") or cfg["duration_h"])
    if not 1 <= duration <= 168:
        raise InvalidRequest("options.duration_h must be 1-168 hours")
    soc_min, soc_max = float(bc["soc_min"]), float(bc["soc_max"])
    init = float(options.get("initial_soc") or cfg["initial_soc"] or soc_max)
    eff = math.sqrt(float(options.get("bess_efficiency") or bc["eff_roundtrip"]))
    cap = bess_kwh * (soc_max - soc_min)
    e0 = bess_kwh * max(0.0, init - soc_min)
    if bess and options.get("initial_soc") is None:
        feeder.assume(
            "island",
            "battery_initial_soc",
            init,
            "bess.container.soc_max",
            "the battery's charge at the start of the outage is not known; it was taken as full",
        )
    starts = [int(options["start_hour"]) % 24] if options.get("start_hour") is not None else list(range(24))
    sims = [_simulate(demand, pv_h, gen_kw, bess_kw, cap, e0, eff, s, duration, gf is not None) for s in starts]
    worst = max(sims, key=lambda r: (r["unserved_kwh"], -r["min_stored_kwh"], -r["start"]))
    need_kwh, need_kw = _needed(demand, pv_h, gen_kw, eff, duration)
    usable_share = max(1e-9, init - soc_min)
    need_kwh_nameplate = need_kwh / usable_share
    if worst["unserved_kwh"] > 0.5:
        reasons.append(
            f"{worst['unserved_kwh']:.0f} kWh unserved in a {duration} h outage starting at {worst['start']:02d}:00"
        )
    vmin, vmax = limits["vmin_pu"], limits["vmax_pu"]
    if flow["solved"]:
        if flow["dead_nodes"]:
            reasons.append(f"{len(flow['dead_nodes'])} island nodes have no voltage in the island power flow")
        if flow["vmin_pu"] < vmin or flow["vmax_pu"] > vmax:
            reasons.append(f"island voltage {flow['vmin_pu']:.3f}-{flow['vmax_pu']:.3f} pu outside {vmin}-{vmax}")
        if flow["max_line_loading_pct"] > limits["line_loading_max_pct"]:
            reasons.append(f"section {flow['max_line_loading_section']} loaded {flow['max_line_loading_pct']:.0f} %")
        if flow["max_transformer_loading_pct"] > limits["transformer_loading_max_pct"]:
            reasons.append(
                f"{flow['max_transformer_loading_device']} loaded {flow['max_transformer_loading_pct']:.0f} %"
            )
        if flow["grid_former_loading_pct"] > 100:
            reasons.append(f"the grid-forming unit is at {flow['grid_former_loading_pct']:.0f} % of its kVA")
        if gf is not None and gf["kind"] == "generator" and flow["grid_former_kw"] < -1:
            reasons.append("surplus PV would push power into the generator; curtailment or a battery is needed")
    holds = not reasons

    summary: dict[str, Any] = {
        "holds": holds,
        "reason": reasons[0] if reasons else "",
        "boundary_section": sid,
        "island_nodes": len(island),
        "island_loads": len(loads),
        "island_peak_load_kw": round(max(load_h), 1),
        "island_energy_kwh_day": round(sum(load_h), 1),
        "pv_kw": round(pv_kw, 1),
        "battery_kw": round(bess_kw, 1),
        "battery_kwh": round(bess_kwh, 1),
        "generator_kw": round(gen_kw, 1),
        "grid_forming": gf["element"] if gf else "",
        "worst_hour": worst_h,
        "duration_h": duration,
        "worst_start_hour": worst["start"],
        "hours_supplied": worst["hours_supplied"],
        "unserved_kwh": round(worst["unserved_kwh"], 1),
        "battery_kwh_needed": round(need_kwh_nameplate, 1),
        "battery_kw_needed": round(need_kw, 1),
        "island_losses_pct": round(loss_frac * 100, 2),
    }
    if flow["solved"]:
        summary.update(
            island_min_voltage_pu=round(flow["vmin_pu"], 5),
            island_max_voltage_pu=round(flow["vmax_pu"], 5),
            island_min_voltage_node=flow["vmin_node"],
            grid_former_kw=round(flow["grid_former_kw"], 1),
            grid_former_kvar=round(flow["grid_former_kvar"], 1),
            grid_former_loading_pct=round(flow["grid_former_loading_pct"], 1),
            island_max_loading_pct=round(max(flow["max_line_loading_pct"], flow["max_transformer_loading_pct"]), 1),
        )

    recs = []
    add_kw = _round_up(need_kw - bess_kw, 10)
    add_kwh = _round_up(need_kwh_nameplate - bess_kwh, 50)
    if not holds and (worst["unserved_kwh"] > 0.5 or gf is None) and (add_kw > 0 or add_kwh > 0 or gf is None):
        kw = max(add_kw, _round_up(add_kwh / 4, 10), 10.0)
        kwh = max(add_kwh, kw)
        at = gf["node"] if gf and gf["node"] else root
        recs.append(
            {
                "title": f"Add a {kw:g} kW / {kwh:g} kWh battery at {at} to carry the island for {duration} h",
                "rank": 1,
                "effect": {"unserved_kwh": -round(worst["unserved_kwh"], 1)},
                "scenario": {
                    "name": "Island battery",
                    "edits": [{"op": "add_der", "kind": "bess", "kw": kw, "kwh": kwh, "at": {"node": at}}],
                },
            }
        )

    # overlay: island nodes and sections by voltage, everything else grey
    node_v: dict[str, float] = flow.get("node_v", {})
    values = []
    for nid in feeder.order:
        if nid in island:
            v = node_v.get(nid)
            values.append(
                {
                    "id": f"node:{nid}",
                    "value": round(v, 4) if v else 0.9,
                    "label": f"{v:.3f} pu (island)" if v else "not supplied in island",
                }
            )
        else:
            values.append({"id": f"node:{nid}", "value": OUTSIDE, "label": "outside the island"})
    for s in feeder.sections.values():
        if not s.downstream or s.downstream not in feeder.node_phases:
            continue
        if s.downstream in island and s.id != sid:
            v = node_v.get(s.downstream)
            values.append(
                {
                    "id": f"section:{s.id}",
                    "value": round(v, 4) if v else 0.9,
                    "label": f"{v:.3f} pu (island)" if v else "not supplied in island",
                }
            )
        else:
            values.append({"id": f"section:{s.id}", "value": OUTSIDE, "label": "outside the island"})
    marks = [marker(feeder, f"section:{sid}", "placement", f"island boundary: {label} opened")]
    for d in der:
        if d["node"]:
            what = {"pv": "PV", "bess": "battery", "generator": "generator"}[d["kind"]]
            size = f"{d['kw']:.0f} kW" + (f" / {d['kwh']:.0f} kWh" if d["kind"] == "bess" else "")
            tag = " (grid-forming)" if gf and d["element"] == gf["element"] else ""
            marks.append(marker(feeder, f"node:{d['node']}", "connection", f"{what} {size}{tag}"))
    if flow["solved"] and flow["vmin_node"]:
        marks.append(marker(feeder, f"node:{flow['vmin_node']}", "worst", f"lowest {flow['vmin_pu']:.3f} pu"))

    rows = [
        {
            "cells": [
                f"{r['hour']:02d}:00",
                r["load_kw"],
                r["pv_kw"],
                r["generator_kw"],
                r["battery_kw"],
                r["stored_kwh"],
                r["unserved_kw"],
            ],
            "ref": None,
            "lonlat": None,
        }
        for r in worst["rows"][:48]
    ]
    return {
        "summary": summary,
        "violations": [],
        "details": {
            "holds": holds,
            "reasons": reasons,
            "boundary": {"section": sid, "label": label, "opened": opened, "root": root},
            "der": [{k: (round(v, 1) if isinstance(v, float) else v) for k, v in d.items()} for d in der],
            "hourly": [
                {
                    "hour": h,
                    "load_kw": round(load_h[h], 1),
                    "demand_kw": round(demand[h], 1),
                    "pv_kw": round(pv_h[h], 1),
                }
                for h in range(24)
            ],
            "outage": {k: v for k, v in worst.items() if k != "rows"} | {"rows": worst["rows"]},
            "by_start": [
                {
                    "start": r["start"],
                    "unserved_kwh": round(r["unserved_kwh"], 1),
                    "hours_supplied": r["hours_supplied"],
                }
                for r in sims
            ],
            "island_flow": {k: v for k, v in flow.items() if k != "node_v"},
            "battery": {
                "usable_kwh": round(cap, 1),
                "initial_kwh": round(e0, 1),
                "efficiency_one_way": round(eff, 4),
                "soc_min": soc_min,
                "soc_max": soc_max,
                "initial_soc": init,
            },
            "note": "steady state at nominal frequency; frequency response, island protection and stability are "
            "not assessed",
        },
        "table": {
            "title": f"Island balance, {duration} h outage from {worst['start']:02d}:00 (kW, kWh)",
            "columns": ["Hour", "Load + losses", "PV", "Generator", "Battery (+ out)", "Stored", "Unserved"],
            "rows": rows,
        },
        "recommendations": recs,
        "overlays": {"island": {"values": values, "markers": [m for m in marks if m]}},
        "primary": "island",
        "level": 1.0,
    }


def _island_flow(
    feeder: Feeder,
    engine: Engine,
    opened: list[str],
    island: set[str],
    der: list[dict[str, Any]],
    gf: dict[str, Any],
    load_h: list[float],
    pv_h: list[float],
    irr: list[float],
    shape: list[float],
    h: int,
    cfg: dict[str, Any],
    options: dict[str, Any],
) -> dict[str, Any]:
    """Open the boundary, replace the grid-forming unit by a voltage source at its bus and solve hour ``h``."""
    for el in opened:
        engine.command(f"Open {el} term=1")
    node = gf["node"]
    ph = feeder.node_phases.get(node) or ("A", "B", "C")
    kv_ln = feeder.node_kv_ln.get(node, feeder.kvll / SQRT3)
    kv = kv_ln if len(ph) == 1 else kv_ln * SQRT3
    vset = float(options.get("vset_pu") or cfg["vset_pu"])
    root = next(iter(sorted(island, key=feeder.order.index)))
    kv_root = feeder.node_kv_ln.get(root, feeder.kvll / SQRT3)
    grounded = False
    if (
        abs(kv_root - kv_ln) > 0.05 * kv_ln
        and len(feeder.node_phases.get(root) or ()) == 3
        and options.get("grounding_bank", True)
    ):
        gb = cfg["grounding_bank"]
        kva = max(float(gb["min_kva"]), max(load_h))
        kvll = kv_root * SQRT3
        engine.command(
            f"New Transformer.gs_island_gnd phases=3 windings=2 buses=[{engine.names.bus(root)}.1.2.3 "
            f"gs_island_gnd_d.1.2.3] conns=[wye delta] kVs=[{kvll:.6g} {kvll:.6g}] kVAs=[{kva:.6g} {kva:.6g}] "
            f"XHL={gb['x_pct']:g} %R={gb['r_pct']:g} %noloadloss=0 %imag=0"
        )
        grounded = True
        feeder.assume(
            f"node:{root}",
            "island_grounding",
            {"kva": round(kva, 1), **gb},
            "microgrid.grounding_bank",
            "the grid-forming unit is behind a delta-wye transformer, so the island's MV network needs a "
            "grounding reference; a grounding bank was assumed at the island's first node",
        )
    engine.command(f"Edit {gf['element']} enabled=no")
    engine.command(
        f"New Vsource.gs_island bus1={engine.names.bus(node)}{terminals(ph)} phases={len(ph)} basekv={kv:.6g} "
        f"pu={vset:g} angle=0 R1=0.0001 X1=0.001 R0=0.0001 X0=0.001"
    )
    engine.sunlit.clear()  # the island's own weather
    engine.battery_schedules.clear()  # and dispatch: a grid-connected schedule does not apply
    for d in der:
        if d["kind"] == "pv":
            engine.command(f"Edit {d['element']} irradiance={irr[h]:.6g}")
    gen_kw = sum(d["kw"] for d in der if d["kind"] == "generator" and d is not gf)
    others = [d for d in der if d["kind"] == "bess" and d is not gf]
    pool = sum(d["kw"] for d in der if d["kind"] == "bess")
    deficit = max(0.0, load_h[h] - pv_h[h] - gen_kw)
    for d in others:
        share = min(1.0, deficit / pool) if pool else 0.0
        name = d["element"].split(".", 1)[1]
        state = f"State=DISCHARGING %Discharge={share * 100:.6g}" if share > 0 else "State=IDLING"
        engine.command(f"Edit Storage.{name} {state}")
    snap = engine.solve(shape[h], hour=h)
    if not snap.converged:
        return {"solved": False, "hour": h}
    dss.Circuit.SetActiveElement("Vsource.gs_island")
    pw = dss.CktElement.Powers()
    n = dss.CktElement.NumPhases()
    gf_kw, gf_kvar = -sum(pw[0 : 2 * n : 2]), -sum(pw[1 : 2 * n : 2])
    der_out = 0.0
    for d in der:
        if d is gf:
            continue
        dss.Circuit.SetActiveElement(d["element"])
        der_out += -sum(dss.CktElement.Powers()[0::2])
    node_v = {k: v for k, v in snap.node_vmin_pu.items() if k in island and v > 0.05}
    vmax = {k: snap.node_vmax_pu[k] for k in node_v}
    secs = {s.id for s in feeder.sections.values() if s.downstream in island}
    lines = {s: v for s, v in snap.section_loading_pct.items() if s in secs}
    trs = {uid: v for uid, v in snap.transformer_loading_pct.items() if feeder.section_of(uid) in secs}
    lo = min(node_v, key=node_v.__getitem__) if node_v else ""
    hi = max(vmax, key=vmax.__getitem__) if vmax else ""
    ls = max(lines, key=lines.__getitem__) if lines else ""
    lt = max(trs, key=trs.__getitem__) if trs else ""
    rating = gf["kva"] or gf["kw"] or 1.0
    return {
        "solved": True,
        "hour": h,
        "grid_forming": gf["element"],
        "node": node,
        "grounding_bank_at": root if grounded else None,
        "grid_former_kw": gf_kw,
        "grid_former_kvar": gf_kvar,
        "grid_former_kva": math.hypot(gf_kw, gf_kvar),
        "grid_former_rating_kva": rating,
        "grid_former_loading_pct": math.hypot(gf_kw, gf_kvar) / rating * 100,
        "other_der_kw": der_out,
        "load_kw": load_h[h],
        "losses_kw": gf_kw + der_out - load_h[h],
        "vmin_pu": node_v[lo] if lo else 0.0,
        "vmin_node": lo,
        "vmax_pu": vmax[hi] if hi else 0.0,
        "dead_nodes": sorted(n for n in island if n not in node_v)[:50],
        "max_line_loading_pct": lines[ls] if ls else 0.0,
        "max_line_loading_section": ls,
        "max_transformer_loading_pct": trs[lt] if lt else 0.0,
        "max_transformer_loading_device": lt,
        "node_v": node_v,
    }
