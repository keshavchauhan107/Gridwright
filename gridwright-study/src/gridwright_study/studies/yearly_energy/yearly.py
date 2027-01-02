"""``yearly_energy``: a year of energy (load, losses, DER), peak, hours outside limits and transformer ageing.

Method (``details.method``):

* ``representative_days`` (default): 12 months x {weekday, weekend} x 24 hours = 576 snapshot solves, each hour
  weighted by the number of calendar days it stands for. Exact for a synthesised year (which is built that way,
  :mod:`gridwright_study.core.yearly`); for a given 8760 profile each group is its average day (peaks smoothed).
* ``hourly``: 8760 chronological solves. ``method: auto`` picks it for a given 8760 profile on a circuit of at most
  ``hourly_max_buses`` buses (about 40 s on a 2,000-bus feeder); ``options.method`` forces either.

OpenDSS's own yearly mode (LoadShapes, EnergyMeter) runs 8760 hours in about 14 s on the largest platform feeder
but only returns meter totals; per-hour voltage and loading checks need a read per hour, so each hour is a snapshot
solve with vectorised reads (all bus voltages, PD element % of normal rating, element losses: about 4 ms).

Per hour: loads at the profile multiplier (loads with their own 24-hour profile follow it x the month / day-type
factor), PV at the hour's irradiance, batteries (Storage) on a daily peak-shaving schedule (discharge in the hours
of highest net demand, recharge in the lowest, round-trip efficiency from ``bess.container``), generators at their
scenario output. Controls start each hour from the compiled state, as in the daily studies.

Transformer loss of life: IEEE C57.91 steady-state hot spot from each hour's loading and ambient temperature,
ageing acceleration ``F_AA = exp(15000/383 - 15000/(theta_H + 273))``; ``F_EQA`` is its yearly mean (1.0 = normal
ageing at 110 C). No thermal time constants: a proxy for ranking, not a thermal study.
"""

from __future__ import annotations

import datetime as dt
import math
import time
from dataclasses import dataclass
from typing import Any

import numpy as np
import opendssdirect as dss

from gridwright_study.config import load_defaults
from gridwright_study.core.engine import BATTERY_PREFIX, Engine
from gridwright_study.core.feeder import Feeder
from gridwright_study.core.overlay import marker
from gridwright_study.core.yearly import (
    MONTHS,
    RepDay,
    YearProfile,
    record_ambient_assumption,
    record_pv_assumption,
    settings,
    year_profile,
)
from gridwright_study.errors import InvalidRequest

SERIES_KINDS = ("conductor", "switch", "jumper", "transformer", "regulator")
# legend for core.overlay.LEGENDS["yearly_losses"] (kept here until the overlay vocabulary lists it)
LEGEND: dict[str, Any] = {
    "title": "Energy losses per year",
    "kind": "sequential",
    "unit": "MWh/yr",
    "worse": "high",
    "stops": [[0, "#fff5eb"], [2, "#fdd0a2"], [7, "#fd8d3c"], [20, "#d94801"], [50, "#7f2704"]],
}


def _prop(full: str, name: str) -> float:
    dss.Text.Command(f"? {full}.{name}")
    try:
        return float(dss.Text.Result())
    except ValueError:
        return 0.0


@dataclass
class _Der:
    full: str  # dss full name, lower case
    kind: str  # pv | bess | generator
    kw: float
    kwh: float = 0.0


class _Circuit:
    """Index maps for vectorised per-hour reads of the compiled circuit (scenario included)."""

    def __init__(self, engine: Engine, feeder: Feeder) -> None:
        names = engine.names
        groups: dict[str, list[int]] = {}
        for i, nn in enumerate(dss.Circuit.AllNodeNames()):
            nid = names.buses.get(nn.split(".", 1)[0].lower())
            if nid is not None:
                groups.setdefault(nid, []).append(i)
        self.nodes = sorted(groups)
        pos, starts = [], []
        for nid in self.nodes:
            starts.append(len(pos))
            pos.extend(groups[nid])
        self.node_pos = np.asarray(pos, dtype=int)
        self.node_starts = np.asarray(starts, dtype=int)

        refs = names.elements
        self.sections = sorted(feeder.sections)
        sec_index = {s: k for k, s in enumerate(self.sections)}
        cond_idx, cond_sec, tr_idx, tr_dev, tr_factor = [], [], [], [], []
        for i, n in enumerate(x.lower() for x in dss.PDElements.AllNames()):
            ref = refs.get(n)
            if ref is None:
                continue
            if ref.kind == "conductor" and ref.section in sec_index:
                cond_idx.append(i)
                cond_sec.append(sec_index[ref.section])
            elif ref.kind == "transformer" and ref.device:
                rating = ref.rating or _prop(n, "kva")
                normh = _prop(n, "normhkva") or rating * 1.1
                tr_idx.append(i)
                tr_dev.append(ref.device)
                tr_factor.append(normh / rating if rating else 1.1)  # % of normhkVA -> % of rated kVA
        self.cond_idx = np.asarray(cond_idx, dtype=int)
        self.cond_sec = np.asarray(cond_sec, dtype=int)
        self.tr_idx = np.asarray(tr_idx, dtype=int)
        self.tr_dev = tr_dev
        self.tr_factor = np.asarray(tr_factor)
        loss_idx, loss_sec = [], []
        pd_names = {x.lower() for x in dss.PDElements.AllNames()}
        pd_idx = []
        for i, n in enumerate(x.lower() for x in dss.Circuit.AllElementNames()):
            if n in pd_names:
                pd_idx.append(i)  # the circuit's losses are the sum over PD elements (as Circuit.Losses)
            ref = refs.get(n)
            if ref is not None and ref.section in sec_index and ref.kind in SERIES_KINDS:
                loss_idx.append(i)
                loss_sec.append(sec_index[ref.section])
        self.loss_idx = np.asarray(loss_idx, dtype=int)
        self.loss_sec = np.asarray(loss_sec, dtype=int)
        self.pd_idx = np.asarray(pd_idx, dtype=int)

        self.der: list[_Der] = []
        for cls, kind, prefix in (
            ("PVsystems", "pv", "pvsystem"),
            ("Storages", "bess", "storage"),
            ("Generators", "generator", "generator"),
        ):
            api = getattr(dss, cls)
            for nm in api.AllNames() if api.Count() else []:
                full = f"{prefix}.{nm.lower()}"
                if kind == "pv":
                    self.der.append(_Der(full, kind, _prop(full, "pmpp")))
                elif kind == "bess":
                    self.der.append(_Der(full, kind, _prop(full, "kwrated"), _prop(full, "kwhrated")))
                else:
                    self.der.append(_Der(full, kind, _prop(full, "kw")))
        self.base_load_kw = 0.0
        i = dss.Loads.First()
        while i > 0:
            if not dss.Loads.Name().startswith(BATTERY_PREFIX):
                self.base_load_kw += dss.Loads.kW()
            i = dss.Loads.Next()

    def der_kw(self) -> dict[str, float]:
        """Output of each DER kind for the last solve (kW, + = into the network)."""
        out = {"pv": 0.0, "bess": 0.0, "generator": 0.0}
        for d in self.der:
            dss.Circuit.SetActiveElement(d.full)
            out[d.kind] += -sum(dss.CktElement.Powers()[0::2])
        return out


def _battery_plan(day: RepDay, base_kw: float, pv_kw: float, eff_rt: float, hours_full: float) -> list[float]:
    """Per hour, the battery output as a share of its rating (+ discharge, - charge) for a peak-shaving day:
    discharge ``hours_full`` rated hours in the hours of highest net demand, recharge (/ efficiency) in the lowest."""
    net = [base_kw * day.load[h] - pv_kw * day.pv[h] for h in range(24)]
    plan = [0.0] * 24
    left = hours_full
    for h in sorted(range(24), key=lambda k: -net[k]):
        if left <= 0:
            break
        plan[h] = min(1.0, left)
        left -= plan[h]
    left = hours_full / eff_rt
    for h in sorted(range(24), key=lambda k: net[k]):
        if left <= 0:
            break
        if plan[h] > 0:
            continue
        plan[h] = -min(1.0, left)
        left += plan[h]
    return plan


def _set_battery(der: list[_Der], share: float, last: list[float | None]) -> None:
    """Battery state for the hour; commands only when the share changes (an Edit forces a slower solve). ``der``:
    without the batteries that follow their own schedule (``Engine.apply_batteries``)."""
    if last[0] is not None and abs(share - last[0]) < 1e-9:
        return
    last[0] = share
    for d in der:
        if d.kind != "bess":
            continue
        name = d.full.split(".", 1)[1]
        if share > 1e-9:
            dss.Text.Command(f"Edit Storage.{name} State=DISCHARGING %Discharge={share * 100:.6g}")
        elif share < -1e-9:
            dss.Text.Command(f"Edit Storage.{name} State=CHARGING %Charge={-share * 100:.6g}")
        else:
            dss.Text.Command(f"Edit Storage.{name} State=IDLING")


def _set_pv(der: list[_Der], irradiance: float) -> None:
    for d in der:
        if d.kind == "pv":
            dss.PVsystems.Name(d.full.split(".", 1)[1])
            dss.PVsystems.Irradiance(irradiance)


def _profile_loads(engine: Engine, hour: int, season: float) -> None:
    """Loads with their own 24-hour profile: that hour's value x the day's seasonal factor."""
    for name, values in engine.load_profiles.items():
        if name not in engine._profile_base:
            dss.Loads.Name(name)
            engine._profile_base[name] = (dss.Loads.kW(), dss.Loads.kvar())
            dss.Text.Command(f"Edit Load.{name} status=fixed")
        kw, kvar = engine._profile_base[name]
        m = values[hour % len(values)] * season
        dss.Text.Command(f"Edit Load.{name} kW={kw * m:.6g} kvar={kvar * m:.6g}")


def _days(profile: YearProfile, method: str) -> list[tuple[RepDay, str]]:
    if method == "representative_days":
        return [(d, f"{MONTHS[d.month - 1]} {'weekend' if d.weekend else 'weekday'}") for d in profile.rep_days()]
    out = []
    dates = [
        x
        for x in (dt.date(profile.year, 1, 1) + dt.timedelta(days=k) for k in range(366))
        if x.year == profile.year and (x.month, x.day) != (2, 29)
    ]
    for d, (month, weekend) in enumerate(profile.days):
        date = dates[d].isoformat()
        load = [profile.load_at(d, h) for h in range(24)]
        pv = [profile.pv_at(d, h) for h in range(24)]
        amb = [profile.ambient(month, h) for h in range(24)]
        out.append((RepDay(month, weekend, 1, load, pv, amb), date))
    return out


def _choose_method(options: dict[str, Any], profile: YearProfile, cfg: dict[str, Any]) -> str:
    method = str(options.get("method") or cfg["method"])
    if method not in ("auto", "hourly", "representative_days"):
        raise InvalidRequest("options.method is auto, hourly or representative_days")
    if method == "auto":
        buses = len(dss.Circuit.AllBusNames())
        hourly = profile.given is not None and buses <= int(cfg["hourly_max_buses"])
        method = "hourly" if hourly else "representative_days"
    return method


def run(
    feeder: Feeder,
    engine: Engine,
    options: dict[str, Any],
    limits: dict[str, float],
    profiles: dict[str, list[float]] | None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    cfg = settings()
    profile = year_profile(feeder, options, profiles)
    method = _choose_method(options, profile, cfg)
    circ = _Circuit(engine, feeder)
    pv_kw = sum(d.kw for d in circ.der if d.kind == "pv")
    bess = [d for d in circ.der if d.kind == "bess"]
    if pv_kw > 0:
        record_pv_assumption(feeder, profile, options)
    if len(circ.tr_idx):
        record_ambient_assumption(feeder, profile, options)
    bc = load_defaults()["bess"]["container"]
    eff_rt = float(options.get("bess_efficiency") or bc["eff_roundtrip"])
    bess_kw = sum(d.kw for d in bess)
    bess_kwh = sum(d.kwh for d in bess)
    own = {f"storage.{name}" for name in engine.battery_schedules}  # follow the schedule the scenario gives them
    planned = [d for d in bess if d.full not in own]  # the others shave the daily peak
    plan_kw = sum(d.kw for d in planned)
    usable = sum(d.kwh for d in planned) * (float(bc["soc_max"]) - float(bc["soc_min"]))
    hours_full = usable / plan_kw if plan_kw > 0 else 0.0
    th = {**cfg["transformer_thermal"], **(options.get("transformer_thermal") or {})}
    if len(circ.tr_idx) and not options.get("transformer_thermal"):
        feeder.assume(
            "transformers",
            "thermal_parameters",
            th,
            "yearly.transformer_thermal",
            "transformer thermal data is not in the network; IEEE C57.91 ONAN defaults were used",
        )
    vmin, vmax = limits["vmin_pu"], limits["vmax_pu"]
    l_max, t_max = limits["line_loading_max_pct"], limits["transformer_loading_max_pct"]

    n_nodes, n_sec, n_tr = len(circ.nodes), len(circ.sections), len(circ.tr_idx)
    sec_loss = np.zeros(n_sec)
    node_uv = np.zeros(n_nodes)
    node_ov = np.zeros(n_nodes)
    cond_ol = np.zeros(len(circ.cond_idx))
    tr_ol = np.zeros(n_tr)
    tr_faa = np.zeros(n_tr)
    tr_peak = np.zeros(n_tr)
    node_lowest = np.full(n_nodes, np.inf)
    keys = ("load", "source", "losses", "pv", "bess", "generator", "export", "uv", "ov", "ol", "hours")
    month = {k: [0.0] * 12 for k in keys}
    month_peak = [0.0] * 12
    month_vmin = [math.inf] * 12
    hod = {k: [0.0] * 24 for k in ("load", "source", "losses", "der")}
    peak = {"kw": -math.inf}
    lowest = {"pu": math.inf}
    non_converged = 0.0
    solves = 0
    bess_out = bess_in = 0.0

    days = _days(profile, method)
    last_share: list[float | None] = [None]
    engine.command("Set mode=snapshot")
    engine.command("Set controlmode=static")
    for day, label in days:
        plan = _battery_plan(day, circ.base_load_kw, pv_kw, eff_rt, hours_full) if plan_kw > 0 else [0.0] * 24
        season = (
            (profile.monthly[day.month - 1] * (profile.weekend_factor if day.weekend else 1.0))
            if (profile.given is None)
            else 1.0
        )
        w = float(day.days)
        m = day.month - 1
        for h in range(24):
            mult = day.load[h]
            engine._restore_controls()
            if engine.load_profiles:
                _profile_loads(engine, h, season)
            if pv_kw > 0:
                _set_pv(circ.der, day.pv[h])
            if plan_kw > 0:
                _set_battery(planned, plan[h], last_share)
            if own:
                engine.apply_batteries(h)
            dss.Text.Command(f"Set loadmult={mult:.6g}")
            solves += 1
            try:
                dss.Solution.Solve()
                engine.hold_bus()
                ok = bool(dss.Solution.Converged())
            except Exception as exc:  # opendssdirect raises on non-convergence
                if "converge" not in str(exc).lower():
                    raise
                ok = False
            if not ok:
                non_converged += w
                continue
            el = np.asarray(dss.Circuit.AllElementLosses())[0::2]  # kW per circuit element
            losses_kw = float(el[circ.pd_idx].sum())
            source_kw = -dss.Circuit.TotalPower()[0]
            der = circ.der_kw() if circ.der else {"pv": 0.0, "bess": 0.0, "generator": 0.0}
            der_total = der["pv"] + der["bess"] + der["generator"]
            load_kw = source_kw + der_total - losses_kw
            if der["bess"] > 0:
                bess_out += der["bess"] * w
            else:
                bess_in -= der["bess"] * w

            v = np.asarray(dss.Circuit.AllBusMagPu())[circ.node_pos]
            vlo = np.minimum.reduceat(v, circ.node_starts)
            vhi = np.maximum.reduceat(v, circ.node_starts)
            live = vlo > 0.05
            uv = live & (vlo < vmin)
            ov = live & (vhi > vmax)
            node_uv += uv * w
            node_ov += ov * w
            np.minimum(node_lowest, np.where(live, vlo, np.inf), out=node_lowest)
            pct = np.asarray(dss.PDElements.AllPctNorm(False))
            cond = pct[circ.cond_idx]
            tr = pct[circ.tr_idx] * circ.tr_factor
            c_ol = cond > l_max
            t_ol = tr > t_max
            cond_ol += c_ol * w
            tr_ol += t_ol * w
            np.maximum(tr_peak, tr, out=tr_peak)
            np.add.at(sec_loss, circ.loss_sec, el[circ.loss_idx] * w)
            if n_tr:
                k = tr / 100
                r = float(th["loss_ratio"])
                d_to = float(th["top_oil_rise_k"]) * ((k * k * r + 1) / (r + 1)) ** float(th["n"])
                d_h = float(th["hot_spot_rise_k"]) * k ** (2 * float(th["m"]))
                theta = day.ambient[h] + d_to + d_h
                tr_faa += np.exp(15000 / 383 - 15000 / (theta + 273)) * w

            any_uv, any_ov = bool(uv.any()), bool(ov.any())
            any_ol = bool(c_ol.any() or t_ol.any())
            for key, val in (
                ("load", load_kw),
                ("source", source_kw),
                ("losses", losses_kw),
                ("pv", der["pv"]),
                ("bess", der["bess"]),
                ("generator", der["generator"]),
                ("export", max(0.0, -source_kw)),
                ("uv", any_uv),
                ("ov", any_ov),
                ("ol", any_ol),
                ("hours", 1.0),
            ):
                month[key][m] += float(val) * w
            hod["load"][h] += load_kw * w
            hod["source"][h] += source_kw * w
            hod["losses"][h] += losses_kw * w
            hod["der"][h] += der_total * w
            month_peak[m] = max(month_peak[m], source_kw)
            if live.any():
                vmin_h = float(vlo[live].min())
                month_vmin[m] = min(month_vmin[m], vmin_h)
                if vmin_h < lowest["pu"]:
                    lowest = {
                        "pu": vmin_h,
                        "node": circ.nodes[int(np.argmin(np.where(live, vlo, np.inf)))],
                        "when": f"{label} {h:02d}:00",
                    }
            if source_kw > peak["kw"]:
                peak = {
                    "kw": source_kw,
                    "when": label,
                    "hour": h,
                    "month": MONTHS[m],
                    "losses_kw": losses_kw,
                    "load_kw": load_kw,
                    "weekend": day.weekend,
                }
    run_s = time.perf_counter() - t0
    return _result(
        feeder,
        profile,
        method,
        circ,
        solves,
        run_s,
        non_converged,
        month,
        month_peak,
        month_vmin,
        hod,
        peak,
        lowest,
        sec_loss,
        node_uv,
        node_ov,
        node_lowest,
        cond_ol,
        tr_ol,
        tr_faa,
        tr_peak,
        pv_kw,
        bess_kw,
        bess_kwh,
        bess_out,
        bess_in,
        limits,
    )


def _result(
    feeder: Feeder,
    profile: YearProfile,
    method: str,
    circ: _Circuit,
    solves: int,
    run_s: float,
    non_converged: float,
    month: dict[str, list[float]],
    month_peak: list[float],
    month_vmin: list[float],
    hod: dict[str, list[float]],
    peak: dict[str, Any],
    lowest: dict[str, Any],
    sec_loss: np.ndarray,
    node_uv: np.ndarray,
    node_ov: np.ndarray,
    node_lowest: np.ndarray,
    cond_ol: np.ndarray,
    tr_ol: np.ndarray,
    tr_faa: np.ndarray,
    tr_peak: np.ndarray,
    pv_kw: float,
    bess_kw: float,
    bess_kwh: float,
    bess_out: float,
    bess_in: float,
    limits: dict[str, float],
) -> dict[str, Any]:
    hours = sum(month["hours"]) or 1.0
    load_mwh = sum(month["load"]) / 1000
    loss_mwh = sum(month["losses"]) / 1000
    source_mwh = sum(month["source"]) / 1000
    der_mwh = (sum(month["pv"]) + sum(month["bess"]) + sum(month["generator"])) / 1000
    has_der = bool(circ.der)
    summary: dict[str, Any] = {
        "method": method,
        "solves": solves,
        "energy_load_mwh": round(load_mwh, 2),
        "energy_source_mwh": round(source_mwh, 2),
        "energy_losses_mwh": round(loss_mwh, 2),
        "losses_pct": round(loss_mwh / load_mwh * 100, 3) if load_mwh > 0 else 0.0,
        "peak_kw": round(peak["kw"], 1) if peak["kw"] > -math.inf else 0.0,
        "peak_when": f"{peak.get('when', '')} {peak.get('hour', 0):02d}:00".strip(),
        "peak_month": peak.get("month", ""),
        "peak_hour": int(peak.get("hour", 0)),
        "peak_losses_kw": round(peak.get("losses_kw", 0.0), 2),
        "load_factor": round(source_mwh * 1000 / (peak["kw"] * hours), 3) if peak["kw"] > 0 else 0.0,
        "hours_undervoltage": round(sum(month["uv"]), 1),
        "hours_overvoltage": round(sum(month["ov"]), 1),
        "hours_overload": round(sum(month["ol"]), 1),
        "lowest_voltage_pu": round(lowest["pu"], 5) if lowest["pu"] < math.inf else 0.0,
        "lowest_voltage_node": lowest.get("node", ""),
        "lowest_voltage_when": lowest.get("when", ""),
        "profile_source": profile.source,
        "climate": profile.climate,
    }
    if non_converged:
        summary["hours_not_converged"] = round(non_converged, 1)
    if has_der:
        summary.update(
            der_energy_mwh=round(der_mwh, 2),
            pv_energy_mwh=round(sum(month["pv"]) / 1000, 2),
            export_energy_mwh=round(sum(month["export"]) / 1000, 2),
        )
        if bess_kw > 0:
            summary.update(
                battery_discharged_mwh=round(bess_out / 1000, 2), battery_charged_mwh=round(bess_in / 1000, 2)
            )
        if sum(month["generator"]):
            summary["generator_energy_mwh"] = round(sum(month["generator"]) / 1000, 2)
    if len(circ.tr_idx):
        feqa = tr_faa / hours
        k = int(np.argmax(feqa))
        summary.update(
            transformer_max_aging_factor=round(float(feqa[k]), 4),
            transformer_max_aging_device=circ.tr_dev[k],
            transformer_loss_of_life_h=round(float(feqa[k]) * 8760, 1),
            transformers_aging_over_1=int((feqa > 1).sum()),
        )

    monthly = []
    rows = []
    for m in range(12):
        ld, ls = month["load"][m] / 1000, month["losses"][m] / 1000
        der_m = (month["pv"][m] + month["bess"][m] + month["generator"][m]) / 1000
        item = {
            "month": MONTHS[m],
            "load_mwh": round(ld, 2),
            "source_mwh": round(month["source"][m] / 1000, 2),
            "losses_mwh": round(ls, 3),
            "losses_pct": round(ls / ld * 100, 3) if ld > 0 else 0.0,
            "peak_kw": round(month_peak[m], 1),
            "der_mwh": round(der_m, 2),
            "pv_mwh": round(month["pv"][m] / 1000, 2),
            "hours_undervoltage": round(month["uv"][m], 1),
            "hours_overvoltage": round(month["ov"][m], 1),
            "hours_overload": round(month["ol"][m], 1),
            "min_voltage_pu": round(month_vmin[m], 5) if month_vmin[m] < math.inf else None,
        }
        monthly.append(item)
        rows.append(
            {
                "cells": [
                    MONTHS[m],
                    item["load_mwh"],
                    item["losses_mwh"],
                    item["losses_pct"],
                    item["peak_kw"],
                    item["der_mwh"],
                    item["hours_undervoltage"],
                    item["hours_overload"],
                ],
                "ref": None,
                "lonlat": None,
            }
        )
    days_n = hours / 24
    hourly_avg = [
        {
            "hour": h,
            "load_kw": round(hod["load"][h] / days_n, 1),
            "source_kw": round(hod["source"][h] / days_n, 1),
            "losses_kw": round(hod["losses"][h] / days_n, 2),
            "der_kw": round(hod["der"][h] / days_n, 1),
        }
        for h in range(24)
    ]
    sec_mwh = {circ.sections[i]: float(sec_loss[i]) / 1000 for i in np.nonzero(sec_loss > 0)[0]}
    ranked = sorted(sec_mwh.items(), key=lambda kv: kv[1], reverse=True)
    uv_nodes = {circ.nodes[i]: round(float(node_uv[i]), 1) for i in np.argsort(-node_uv)[:100] if node_uv[i] > 0}
    ov_nodes = {circ.nodes[i]: round(float(node_ov[i]), 1) for i in np.argsort(-node_ov)[:100] if node_ov[i] > 0}
    ol_sec: dict[str, float] = {}
    for j in np.nonzero(cond_ol > 0)[0]:
        sid = circ.sections[circ.cond_sec[j]]
        ol_sec[sid] = max(ol_sec.get(sid, 0.0), round(float(cond_ol[j]), 1))
    trs = []
    if len(circ.tr_idx):
        feqa = tr_faa / hours
        for i in np.argsort(-feqa)[:50]:
            trs.append(
                {
                    "device": circ.tr_dev[i],
                    "aging_factor": round(float(feqa[i]), 4),
                    "loss_of_life_h": round(float(feqa[i]) * 8760, 1),
                    "max_loading_pct": round(float(tr_peak[i]), 1),
                    "hours_overload": round(float(tr_ol[i]), 1),
                }
            )
    note = (
        "12 months x weekday/weekend x 24 h, weighted by day counts"
        if method == "representative_days"
        else "8760 chronological hourly solves"
    )
    top = ranked[0] if ranked else None
    marks = [marker(feeder, f"section:{top[0]}", "worst", f"{top[1]:.1f} MWh/yr lost")] if top else []
    if lowest.get("node") and summary["hours_undervoltage"] > 0:
        marks.append(marker(feeder, f"node:{lowest['node']}", "worst", f"lowest {lowest['pu']:.3f} pu"))
    return {
        "summary": summary,
        "violations": [],
        "details": {
            "method": method,
            "method_note": note,
            "solves": solves,
            "run_s": round(run_s, 2),
            "profile": {
                "source": profile.source,
                "climate": profile.climate,
                "year": profile.year,
                "daily": [round(x, 4) for x in profile.daily],
                "monthly": profile.monthly,
                "weekend_factor": profile.weekend_factor,
                "pv_monthly": profile.pv_monthly if pv_kw > 0 else None,
            },
            "der": {
                "pv_kw": round(pv_kw, 1),
                "battery_kw": round(bess_kw, 1),
                "battery_kwh": round(bess_kwh, 1),
                "generator_kw": round(sum(d.kw for d in circ.der if d.kind == "generator"), 1),
            },
            "peak": {k: (round(v, 2) if isinstance(v, float) else v) for k, v in peak.items()},
            "monthly": monthly,
            "hourly_average": hourly_avg,
            "sections_mwh": {k: round(v, 3) for k, v in ranked[:200]},
            "undervoltage_hours_by_node": uv_nodes,
            "overvoltage_hours_by_node": ov_nodes,
            "overload_hours_by_section": dict(sorted(ol_sec.items(), key=lambda kv: -kv[1])[:100]),
            "transformers": trs,
            "limits": {
                k: limits[k] for k in ("vmin_pu", "vmax_pu", "line_loading_max_pct", "transformer_loading_max_pct")
            },
        },
        "table": {
            "title": f"Energy by month ({profile.year}, {note})",
            "columns": [
                "Month",
                "Load (MWh)",
                "Losses (MWh)",
                "Losses (%)",
                "Peak (kW)",
                "DER (MWh)",
                "Hours < Vmin",
                "Overload hours",
            ],
            "rows": rows,
        },
        "recommendations": [],
        "overlays": {
            "yearly_losses": {
                "values": [
                    {"id": f"section:{k}", "value": round(v, 3), "label": f"{v:.2f} MWh/yr"} for k, v in ranked if v > 0
                ],
                "markers": [m for m in marks if m],
            }
        },
        "primary": "yearly_losses",
        "level": 1.0,
    }
