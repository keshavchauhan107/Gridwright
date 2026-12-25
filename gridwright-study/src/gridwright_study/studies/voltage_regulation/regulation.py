"""``voltage_regulation``: how the voltage controls behave over a day, and how far the voltage can be lowered (CVR).

1. Controls: every regulator (RegControl) and switched capacitor (CapControl) with its settings. A day is solved
   hour by hour *keeping* the control state from one hour to the next, so tap changes and capacitor switchings are
   counted as they would happen.
2. Conservation voltage reduction: loads become voltage-dependent (OpenDSS load model 4: P ~ V^cvr_watts,
   Q ~ V^cvr_vars; factors from the options or the defaults file, reported as an assumption). The source set point
   is lowered in steps (regulator set points with it, in proportion) while the lowest voltage of the day stays at or
   above ``vmin_pu``; the energy, peak and losses at the lowest acceptable set point are compared with today's.
"""

from __future__ import annotations

from typing import Any

import opendssdirect as dss

from gridwright_study.config import load_defaults
from gridwright_study.core.engine import Engine, Snapshot
from gridwright_study.core.feeder import Feeder
from gridwright_study.core.overlay import marker
from gridwright_study.core.timeseries import load_shape
from gridwright_study.core.violations import finding

TAP_STEP = 0.00625  # 5/8 % per step, the usual 32-step regulator


def _vmin(s: Snapshot) -> float:
    return min((v for v in s.node_vmin_pu.values() if v > 0.05), default=0.0)


def _controls(engine: Engine) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    regs, caps = [], []
    i = dss.RegControls.First()
    while i > 0:
        tr = dss.RegControls.Transformer().lower()
        ref = engine.names.elements.get(f"transformer.{tr}")
        regs.append(
            {
                "name": dss.RegControls.Name(),
                "transformer": tr,
                "device": ref.device if ref else None,
                "vreg": dss.RegControls.ForwardVreg(),
                "band": dss.RegControls.ForwardBand(),
            }
        )
        i = dss.RegControls.Next()
    i = dss.CapControls.First()
    while i > 0:
        cap = dss.CapControls.Capacitor().lower()
        ref = engine.names.elements.get(f"capacitor.{cap}")
        caps.append(
            {
                "name": dss.CapControls.Name(),
                "capacitor": cap,
                "device": ref.device if ref else None,
                "on_v": dss.CapControls.ONSetting(),
                "off_v": dss.CapControls.OFFSetting(),
            }
        )
        i = dss.CapControls.Next()
    return regs, caps


def _state(regs: list[dict[str, Any]], caps: list[dict[str, Any]]) -> tuple[dict[str, float], dict[str, int]]:
    taps, states = {}, {}
    for r in regs:
        dss.Transformers.Name(r["transformer"])
        dss.Transformers.Wdg(2)
        taps[r["transformer"]] = dss.Transformers.Tap()
    for c in caps:
        dss.Capacitors.Name(c["capacitor"])
        states[c["capacitor"]] = int(sum(dss.Capacitors.States()))
    return taps, states


def _day(engine: Engine, shape: list[float], regs: list[dict[str, Any]], caps: list[dict[str, Any]]) -> dict[str, Any]:
    """Solve the day keeping control state hour to hour; count tap steps and capacitor switchings."""
    engine.solve(shape[0], hour=0)  # starts from the compiled control state
    prev_t, prev_c = _state(regs, caps)
    snaps, tap_ops, cap_ops = [], dict.fromkeys(prev_t, 0), dict.fromkeys(prev_c, 0)
    tap_range = {k: [v, v] for k, v in prev_t.items()}
    for h, mult in enumerate(shape):
        snaps.append(engine.solve(mult, keep_controls=True, hour=h))
        t, c = _state(regs, caps)
        for k, v in t.items():
            tap_ops[k] += round(abs(v - prev_t[k]) / TAP_STEP)
            tap_range[k] = [min(tap_range[k][0], v), max(tap_range[k][1], v)]
        for k, v in c.items():
            cap_ops[k] += int(v != prev_c[k])
        prev_t, prev_c = t, c
    return {"snaps": snaps, "tap_ops": tap_ops, "cap_ops": cap_ops, "tap_range": tap_range}


def run(
    feeder: Feeder,
    engine: Engine,
    options: dict[str, Any],
    limits: dict[str, float],
    profiles: dict[str, list[float]] | None,
) -> dict[str, Any]:
    shape = load_shape(feeder, options, profiles)
    regs, caps = _controls(engine)
    max_taps = int(options.get("max_tap_ops_per_day") or 30)
    max_switch = int(options.get("max_cap_ops_per_day") or 4)

    # 1. the day as it is, with the controls acting
    day = _day(engine, shape, regs, caps)
    base = day["snaps"]
    findings = []
    rows = []
    by_device: dict[str, list[dict[str, Any]]] = {}
    for r in regs:  # a three-phase regulator is one RegControl per phase: one row per device
        by_device.setdefault(r["device"] or r["name"], []).append(r)
    for dev, units in by_device.items():
        ops = max(day["tap_ops"].get(u["transformer"], 0) for u in units)
        lo = min(day["tap_range"].get(u["transformer"], [1.0, 1.0])[0] for u in units)
        hi = max(day["tap_range"].get(u["transformer"], [1.0, 1.0])[1] for u in units)
        r = units[0]
        rows.append(
            {
                "cells": [
                    dev,
                    f"regulator ({len(units)} phase{'s' if len(units) > 1 else ''})",
                    f"vreg {r['vreg']:g} V, band {r['band']:g} V",
                    ops,
                    f"{(lo - 1) / TAP_STEP:+.0f}..{(hi - 1) / TAP_STEP:+.0f}",
                ],
                "ref": r["device"],
                "lonlat": _ll(feeder, r["device"]),
            }
        )
        if ops > max_taps:
            findings.append(
                finding(
                    "STUDY-REG-001",
                    "warning",
                    "Regulator works hard",
                    f"{dev} makes {ops} tap changes a day (more than {max_taps}); its band may be too narrow",
                    feeder.code,
                    [r["device"]] if r["device"] else [],
                    value=ops,
                    limit=max_taps,
                    suggestion="Widen the band or add time delay",
                )
            )
    for c in caps:
        ops = day["cap_ops"].get(c["capacitor"], 0)
        rows.append(
            {
                "cells": [
                    c["device"] or c["name"],
                    "switched capacitor",
                    f"on {c['on_v'] / 120:.3f} / off {c['off_v'] / 120:.3f} pu",
                    ops,
                    "",
                ],
                "ref": c["device"],
                "lonlat": _ll(feeder, c["device"]),
            }
        )
        if ops > max_switch:
            findings.append(
                finding(
                    "STUDY-REG-002",
                    "warning",
                    "Capacitor switches often",
                    f"{c['device']} switches {ops} times a day (more than {max_switch})",
                    feeder.code,
                    [c["device"]] if c["device"] else [],
                    value=ops,
                    limit=max_switch,
                    suggestion="Separate the on and off settings further",
                )
            )

    # 2. conservation voltage reduction with voltage-dependent loads
    d = load_defaults()["load"]
    cvr_w = float(options.get("cvr_watts") or d.get("cvr_watts", 0.8))
    cvr_v = float(options.get("cvr_vars") or d.get("cvr_vars", 3.0))
    if not options.get("cvr_watts"):
        feeder.assume(
            "loads",
            "cvr_factors",
            {"watts": cvr_w, "vars": cvr_v},
            "load.cvr_watts",
            "how load power follows voltage is not in the data; typical CVR factors were used",
        )
    for name in engine.names.loads:
        engine.command(f"Edit Load.{name} model=4 CVRwatts={cvr_w:g} CVRvars={cvr_v:g}")
    dss.Vsources.Name("source")
    pu0 = dss.Vsources.PU()
    vreg0 = {r["name"]: r["vreg"] for r in regs}

    def at(pu: float) -> list[Snapshot]:
        engine.command(f"Edit Vsource.source pu={pu:.6g}")
        for r in regs:
            engine.command(f"Edit RegControl.{r['name']} vreg={vreg0[r['name']] * pu / pu0:.6g}")
        return _day(engine, shape, regs, caps)["snaps"]

    step = float(options.get("cvr_step_pu") or 0.005)
    vmin_lim = limits["vmin_pu"] + float(options.get("vmin_margin_pu") or 0.0)
    ref_day = at(pu0)
    curve = [_summ(pu0, ref_day)]
    best_pu, best_day = pu0, ref_day
    if min(_vmin(s) for s in ref_day) >= vmin_lim:
        for k in range(1, int(options.get("cvr_max_steps") or 12) + 1):
            pu = round(pu0 - k * step, 5)
            snaps = at(pu)
            curve.append(_summ(pu, snaps))
            if min(_vmin(s) for s in snaps) < vmin_lim:
                break
            best_pu, best_day = pu, snaps
    e0 = sum(s.load_kw + s.losses_kw for s in ref_day)
    e1 = sum(s.load_kw + s.losses_kw for s in best_day)
    p0 = max(s.source_kw for s in ref_day)
    p1 = max(s.source_kw for s in best_day)
    h_peak = max(range(24), key=lambda h: ref_day[h].source_kw)
    summary = {
        "regulators": len(regs),
        "switched_capacitors": len(caps),
        "tap_ops_per_day": sum(day["tap_ops"].values()),
        "capacitor_switchings_per_day": sum(day["cap_ops"].values()),
        "lowest_voltage_today_pu": round(min(_vmin(s) for s in base), 5),
        "cvr_setpoint_today_pu": round(pu0, 4),
        "cvr_setpoint_pu": round(best_pu, 4),
        "cvr_energy_saving_kwh": round(e0 - e1, 1),
        "cvr_energy_saving_pct": round((e0 - e1) / e0 * 100, 2) if e0 else 0.0,
        "cvr_peak_reduction_kw": round(p0 - p1, 1),
        "cvr_lowest_voltage_pu": round(min(_vmin(s) for s in best_day), 5),
    }
    if best_pu == pu0:
        summary["cvr_note"] = (
            "the lowest voltage of the day is already at or below the limit"
            if curve[0]["min_voltage_pu"] <= vmin_lim + step
            else "no lower set point keeps the voltage within limits"
        )
    recs = []
    if best_pu < pu0:
        edits: list[dict[str, Any]] = [{"op": "set_source", "pu": round(best_pu, 4)}]
        for r in regs:
            if r["device"]:
                edits.append(
                    {
                        "op": "set_control",
                        "device": r["device"],
                        "params": {"vreg": round(vreg0[r["name"]] * best_pu / pu0, 2)},
                    }
                )
        recs.append(
            {
                "title": f"Lower the source set point to {best_pu:.3f} pu (CVR)",
                "rank": 1,
                "effect": {
                    "energy_kwh_per_day": round(e1 - e0, 1),
                    "peak_kw": round(p1 - p0, 1),
                    "lowest_voltage_pu": summary["cvr_lowest_voltage_pu"],
                },
                "scenario": {"name": f"CVR {best_pu:.3f} pu", "edits": edits},
            }
        )
    if not rows:
        rows = [
            {
                "cells": [
                    f"{c['pu']:.3f} pu",
                    "set point",
                    f"{c['energy_kwh']:.0f} kWh/day",
                    "",
                    f"lowest {c['min_voltage_pu']:.3f} pu",
                ],
                "ref": None,
                "lonlat": None,
            }
            for c in curve
        ]
    return {
        "summary": summary,
        "violations": findings,
        "details": {
            "controls": {
                "regulators": regs,
                "capacitors": caps,
                "tap_ops": day["tap_ops"],
                "capacitor_switchings": day["cap_ops"],
            },
            "cvr_curve": curve,
            "cvr_factors": {"watts": cvr_w, "vars": cvr_v},
            "shape": shape,
            "hourly": [
                {
                    "hour": h,
                    "min_voltage_today_pu": round(_vmin(base[h]), 5),
                    "min_voltage_cvr_pu": round(_vmin(best_day[h]), 5),
                    "source_kw_today": round(ref_day[h].source_kw, 1),
                    "source_kw_cvr": round(best_day[h].source_kw, 1),
                }
                for h in range(24)
            ],
        },
        "table": {
            "title": "Voltage controls over the day" if regs or caps else "CVR set points tried",
            "columns": ["Device", "Kind", "Settings", "Operations/day", "Tap range"],
            "rows": rows,
        },
        "recommendations": recs,
        "overlays": {},
        "primary": "delta_voltage" if best_pu < pu0 else "voltage",
        "level": shape[h_peak],
        "peak_snaps": (ref_day[h_peak], best_day[h_peak]),
    }


def _summ(pu: float, snaps: list[Snapshot]) -> dict[str, Any]:
    return {
        "pu": round(pu, 5),
        "energy_kwh": round(sum(s.load_kw + s.losses_kw for s in snaps), 1),
        "peak_kw": round(max(s.source_kw for s in snaps), 1),
        "min_voltage_pu": round(min(_vmin(s) for s in snaps), 5),
    }


def _ll(feeder: Feeder, uid: str | None) -> list[float] | None:
    if not uid:
        return None
    mk = marker(feeder, uid, "worst", "")
    return mk["geometry"]["coordinates"] if mk else None
