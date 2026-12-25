"""``harmonics``: voltage distortion from non-linear loads and inverters, and capacitor resonance.

1. Resonance: at every capacitor, the parallel-resonance order h_r = sqrt(MVAsc / Mvar) with the short-circuit level
   of its bus (one fault study). Close to a characteristic order (within ``resonance_band``) -> STUDY-PQ-003.
2. Distortion: each load gets a current spectrum. A load's own spectrum (``options.spectrum_by_load`` by device id, or
   the ``harmonic_spectrum`` attribute of its device) is used as it is. Otherwise the spectrum of its consumer class
   (``options.spectrum_by_class``, ``options.spectrum`` for every class, else the defaults file: an assumption) is
   scaled by the class's share of non-linear load (``nonlinear_share``). PV keeps
   OpenDSS's inverter spectrum. The fundamental is solved, then each harmonic on its own (``Solve mode=harmonics``
   with one order), and per node THD = sqrt(sum (Vh / V1)^2) and the largest single harmonic are compared with the
   IEEE 519 voltage limits (medium voltage 5 % / 3 %, low voltage 8 % / 5 %).
"""

from __future__ import annotations

import math
from typing import Any

import opendssdirect as dss

from gridwright_study.config import load_defaults
from gridwright_study.core.engine import Engine
from gridwright_study.core.feeder import SQRT3, Feeder
from gridwright_study.core.overlay import marker
from gridwright_study.core.violations import finding


def _bus_v(bus: str) -> list[float]:
    """Voltage magnitude of the phase conductors (1-3) of a bus; neutrals read 0 so they never count."""
    dss.Circuit.SetActiveBus(bus)
    mags = dss.Bus.VMagAngle()[0::2]
    return [m if node in (1, 2, 3) else 0.0 for node, m in zip(dss.Bus.Nodes(), mags, strict=False)]


def run(feeder: Feeder, engine: Engine, options: dict[str, Any], limits: dict[str, float]) -> dict[str, Any]:
    d = load_defaults()["harmonics"]
    orders = [int(h) for h in options.get("harmonics") or d["orders"]]
    spectrum = {int(k): float(v) for k, v in (options.get("spectrum") or d["spectrum_pct"]).items()}
    by_class = {
        str(c).lower(): {int(k): float(v) for k, v in spec.items()}
        for c, spec in {**(d.get("spectrum_pct_by_class") or {}), **(options.get("spectrum_by_class") or {})}.items()
    }
    if options.get("spectrum"):  # one spectrum given for every class
        by_class = dict.fromkeys(by_class, spectrum)
    by_load = {str(k): {int(h): float(v) for h, v in spec.items()} for k, spec in
               (options.get("spectrum_by_load") or {}).items()}  # fmt: skip
    shares = {str(k).lower(): float(v) for k, v in (options.get("nonlinear_share") or d["nonlinear_share"]).items()}
    band = float(options.get("resonance_band") or d["resonance_band"])
    level = float(options.get("load_level") or 1.0)
    names = engine.names

    # 1. resonance at the capacitors
    engine.solve(level)  # PV and storage need an initialised power flow before a fault study
    engine.command("Solve mode=faultstudy")
    caps = []
    i = dss.Capacitors.First()
    while i > 0:
        name = dss.Capacitors.Name()
        dss.Circuit.SetActiveElement(f"Capacitor.{name}")
        in_service = dss.CktElement.Enabled() and not dss.CktElement.IsOpen(1, 0) and any(dss.Capacitors.States())
        if in_service:
            bus = dss.CktElement.BusNames()[0].split(".", 1)[0].lower()
            kvar = dss.Capacitors.kvar()
            dss.Circuit.SetActiveBus(bus)
            z1 = dss.Bus.Zsc1()
            kv_ll = dss.Bus.kVBase() * SQRT3
            if len(z1) >= 2 and abs(complex(z1[0], z1[1])) > 0 and kvar > 0:
                mva_sc = kv_ll**2 / abs(complex(z1[0], z1[1]))
                hr = math.sqrt(mva_sc / (kvar / 1000))
                ref = names.elements.get(f"capacitor.{name.lower()}")
                near = min(d["characteristic"], key=lambda h: abs(h - hr))
                caps.append(
                    {
                        "capacitor": ref.device if ref and ref.device else name,
                        "node": names.buses.get(bus),
                        "kvar": kvar,
                        "mva_sc": round(mva_sc, 2),
                        "resonance_order": round(hr, 2),
                        "nearest_harmonic": near,
                        "risk": abs(near - hr) <= band,
                    }
                )
        i = dss.Capacitors.Next()

    # 2. spectra on the loads: the load's own, else its class's x the class's non-linear share
    made: dict[tuple[tuple[int, float], ...], str] = {}
    source = {"load": 0, "class": 0}
    i = dss.Loads.First()
    loads, empty = [], []
    while i > 0:
        (loads if abs(dss.Loads.kW()) > 1e-6 else empty).append(dss.Loads.Name())
        i = dss.Loads.Next()
    for ld in empty:  # a 0 kW load becomes an infinite impedance in harmonics mode and turns every voltage NaN
        engine.command(f"Edit Load.{ld} enabled=no")
    for ld in loads:
        info = names.loads.get(ld.lower())
        if info is None:
            continue
        dev = feeder.device(str(info.get("device_id")), "spot_load") or {}
        own = by_load.get(str(info.get("device_id"))) or (dev.get("attributes") or {}).get("harmonic_spectrum")
        if own:
            spec = {int(h): float(v) for h, v in own.items()}
            source["load"] += 1
        else:
            cls = (info.get("consumer_class") or "default").lower()
            share = shares.get(cls, shares.get("default", 0.3))
            spec = {h: v * share for h, v in by_class.get(cls, spectrum).items()}
            source["class"] += 1
        key = tuple(sorted((h, round(v, 4)) for h, v in spec.items() if h > 1))
        if key not in made:
            sname = f"gs_spec{len(made)}"
            hs = [1, *[h for h, _ in key]]
            mags = [100.0, *[v for _, v in key]]
            engine.command(
                f"New Spectrum.{sname} numharm={len(hs)} harmonic=[{' '.join(map(str, hs))}] "
                f"%mag=[{' '.join(f'{m:.4g}' for m in mags)}] angle=[{' '.join('0' for _ in hs)}]"
            )
            made[key] = sname
        engine.command(f"Edit Load.{ld} spectrum={made[key]}")
    if source["class"]:
        feeder.assume(
            "loads",
            "harmonic_spectrum",
            {"loads_with_class_spectrum": source["class"], "nonlinear_share": shares,
             "spectrum_pct_by_class": {c: by_class[c] for c in sorted(by_class)}},
            "harmonics.spectrum_pct_by_class",
            "harmonic emission of the loads is not in the data; a typical spectrum of the non-linear equipment of "
            "each consumer class was used",
        )  # fmt: skip

    snap = engine.solve(level)
    if not snap.converged:
        return _not_assessed(feeder, level, caps, "the fundamental power flow does not converge")
    node_bus = {nid: b for b, nid in names.buses.items() if nid in feeder.energised}
    v1 = {n: _bus_v(b) for n, b in node_bus.items()}
    for n, b in node_bus.items():  # a phase that is (almost) dead at the fundamental has no meaningful THD
        floor = 0.2 * names.bus_kv_ln.get(b.lower(), feeder.node_kv_ln.get(n, 0.0)) * 1000
        v1[n] = [x if x > floor else 0.0 for x in v1[n]]
    sq: dict[str, list[float]] = {n: [0.0] * len(v) for n, v in v1.items()}
    worst_h: dict[str, tuple[int, float]] = {}
    for h in orders:
        engine.command(f"Set harmonics=[{h}]")
        engine.command("Solve mode=harmonics")
        for n, b in node_bus.items():
            vh = _bus_v(b)
            for k, base in enumerate(v1[n]):
                if base > 1e-6 and k < len(vh) and math.isfinite(vh[k]) and math.isfinite(base):
                    ratio = vh[k] / base * 100
                    sq[n][k] += ratio**2
                    if ratio > worst_h.get(n, (0, -1.0))[1]:
                        worst_h[n] = (h, ratio)
    engine.command(f"Set frequency={engine.export.frequency_hz:g}")
    engine.command("Set mode=snapshot")

    thd = {n: math.sqrt(max(vals)) for n, vals in sq.items() if vals and any(x > 0 for x in vals)}
    findings = []
    lim = d["limits"]
    rows = []
    for n, t in sorted(thd.items(), key=lambda kv: -kv[1]):
        mv = feeder.node_kv_ln.get(n, 0) * SQRT3 > 1.0
        t_lim = float(options.get("thd_limit_pct") or (lim["mv_thd"] if mv else lim["lv_thd"]))
        i_lim = float(options.get("individual_limit_pct") or (lim["mv_individual"] if mv else lim["lv_individual"]))
        h, ind = worst_h.get(n, (0, 0.0))
        if t > t_lim and len(findings) < 200:
            findings.append(
                finding(
                    "STUDY-PQ-001",
                    "error",
                    "Voltage distortion too high",
                    f"Node {n}: THD {t:.2f}% (limit {t_lim:g}%)",
                    feeder.code,
                    [f"node:{n}"],
                    value=round(t, 3),
                    limit=t_lim,
                    suggestion="Filter the largest harmonic sources or move capacitors away from resonance",
                )
            )
        elif ind > i_lim and len(findings) < 200:
            findings.append(
                finding(
                    "STUDY-PQ-002",
                    "warning",
                    "Single harmonic too high",
                    f"Node {n}: harmonic {h} at {ind:.2f}% (limit {i_lim:g}%)",
                    feeder.code,
                    [f"node:{n}"],
                    value=round(ind, 3),
                    limit=i_lim,
                )
            )
        if len(rows) < 20:
            mk = marker(feeder, f"node:{n}", "worst", "")
            rows.append(
                {
                    "cells": [n, "MV" if mv else "LV", round(t, 3), h, round(ind, 3)],
                    "ref": f"node:{n}",
                    "lonlat": mk["geometry"]["coordinates"] if mk else None,
                }
            )
    for c in caps:
        if c["risk"]:
            findings.append(
                finding(
                    "STUDY-PQ-003",
                    "warning",
                    "Capacitor near resonance",
                    f"{c['capacitor']} ({c['kvar']:g} kvar) resonates near harmonic {c['resonance_order']} "
                    f"(close to the {c['nearest_harmonic']}th)",
                    feeder.code,
                    [c["capacitor"]] if ":" in str(c["capacitor"]) else [],
                    value=c["resonance_order"],
                    suggestion="Change the bank size, switch it off at light load or add a detuning reactor",
                )
            )
    worst = max(thd.items(), key=lambda kv: kv[1]) if thd else (None, 0.0)
    summary = {
        "max_thd_pct": round(worst[1], 3),
        "max_thd_node": worst[0],
        "nodes_over_thd": sum(1 for f in findings if f["rule_id"] == "STUDY-PQ-001"),
        "nodes_over_individual": sum(1 for f in findings if f["rule_id"] == "STUDY-PQ-002"),
        "highest_order": max(orders),
        "capacitors": len(caps),
        "resonance_risks": sum(1 for c in caps if c["risk"]),
        "converged_fundamental": snap.converged,
    }
    marks = [marker(feeder, f"node:{worst[0]}", "worst", f"THD {worst[1]:.2f}%")] if worst[0] else []
    marks += [
        marker(feeder, c["capacitor"], "failing_device", f"resonance h={c['resonance_order']}")
        for c in caps
        if c["risk"] and ":" in str(c["capacitor"])
    ]
    values = [{"id": f"node:{n}", "value": round(t, 3), "label": f"THD {t:.2f}%"} for n, t in thd.items()]
    values += [
        {"id": f"section:{sid}", "value": round(thd[s.downstream], 3), "label": f"THD {thd[s.downstream]:.2f}%"}
        for sid, s in feeder.sections.items()
        if s.downstream in thd
    ]
    return {
        "summary": summary,
        "violations": findings,
        "details": {
            "capacitors": caps,
            "orders": orders,
            "spectrum_pct": spectrum,
            "spectrum_pct_by_class": by_class,
            "spectrum_source": source,
            "nonlinear_share": shares,
            "worst_by_node": {
                n: {"thd_pct": round(thd[n], 3), "worst_order": worst_h.get(n, (0, 0))[0]}
                for n in sorted(thd, key=lambda k: -thd[k])[:100]
            },
        },
        "table": {
            "title": "Most distorted nodes",
            "columns": ["Node", "Level", "THD (%)", "Worst harmonic", "Its %"],
            "rows": rows,
        },
        "recommendations": [],
        "overlays": {"thd": {"values": values, "markers": [m for m in marks if m]}},
        "primary": "thd",
        "level": level,
    }


def _not_assessed(feeder: Feeder, level: float, caps: list[dict[str, Any]], why: str) -> dict[str, Any]:
    return {
        "summary": {
            "assessed": False,
            "reason": why,
            "capacitors": len(caps),
            "resonance_risks": sum(1 for c in caps if c["risk"]),
        },
        "violations": [],
        "details": {"capacitors": caps},
        "table": {
            "title": "Most distorted nodes",
            "columns": ["Node", "Level", "THD (%)", "Worst harmonic", "Its %"],
            "rows": [],
        },
        "recommendations": [],
        "overlays": {},
        "primary": "voltage",
        "level": level,
    }
