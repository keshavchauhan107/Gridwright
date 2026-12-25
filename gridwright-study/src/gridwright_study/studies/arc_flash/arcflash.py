"""``arc_flash``: IEEE 1584-2018 incident energy, arc-flash boundary and PPE category (docs/studies/arc-flash.md).

For every energised node (medium voltage, and low voltage behind the distribution transformers unless
``include_lv`` is false) and every protective device location:

1. Bolted three-phase fault current ``Ibf`` from the fault study (:func:`protection.bus_faults`; a single-phase bus
   uses its line-to-ground current with the three-phase model, which IEEE 1584 accepts as conservative).
2. The 2018 model, electrode configuration VCB (vertical conductors in a box), with the typical gap, working
   distance and enclosure of the voltage class (IEEE 1584-2018 tables; ``classes`` in the defaults):

   * intermediate average arcing currents at 600 V, 2.7 kV and 14.3 kV (Eq. 1, Table 1) and the final arcing
     current by interpolation (Eq. 16-18) or, at or below 600 V, by Eq. 25;
   * the arcing-current variation factor (Eq. 2, Table 2) for the reduced arcing current
     ``Iarc_min = Iarc (1 - 0.5 VarCf)``;
   * the enclosure size correction factor CF (typical enclosure, Tables 6-7);
   * incident energy (Eq. 3-6, Table 3) and arc-flash boundary at 1.2 cal/cm^2 (Eq. 7-10), interpolated in voltage
     like the current (Eq. 19-24).

3. Arc duration: the clearing time of the protective device that clears a fault there (the nearest one upstream on
   the energised tree; at a device's own location the device above it), from the curves of
   ``protection_coordination`` at the arcing current referred to the device's voltage. Both the full and the
   reduced arcing current are evaluated with their own clearing time and the larger energy is kept. A clearing time
   over ``max_arc_duration_s`` (2 s), or a device that does not see the arc, is capped at 2 s (IEEE 1584-2018
   B.1.2, the 2-second rule).
4. PPE category by the arc rating it needs (NFPA 70E: 1 = 4, 2 = 8, 3 = 25, 4 = 40 cal/cm^2); above 40 cal/cm^2 no
   PPE category applies (STUDY-AF-001); above 8 cal/cm^2 category 3 or 4 is needed (STUDY-AF-002).

Model range: 208 V-15 kV, Ibf 0.5-106 kA (<= 600 V) or 0.2-65 kA (above). Outside it the inputs are clamped to the
range and the location is marked ``out_of_range``; above 15 kV the 15 kV result is reported.
"""

from __future__ import annotations

import math
from typing import Any

from gridwright_study.config import load_defaults
from gridwright_study.core.engine import Engine
from gridwright_study.core.feeder import SQRT3, Feeder
from gridwright_study.core.overlay import marker
from gridwright_study.core.violations import finding
from gridwright_study.studies.protection_coordination.coordination import PDev, build_model
from gridwright_study.studies.protection_coordination.coordination import config as tcc_config

DEFAULTS: dict[str, Any] = {
    "electrode": "VCB",
    "classes": [  # IEEE 1584-2018 typical equipment by system voltage (kV line-to-line, upper bound)
        {
            "name": "lv",
            "max_kv": 0.6,
            "equipment": "LV switchgear",
            "gap_mm": 32,
            "distance_mm": 609.6,
            "enclosure_mm": [508, 508, 508],
        },
        {
            "name": "mv5",
            "max_kv": 5.0,
            "equipment": "5 kV switchgear",
            "gap_mm": 104,
            "distance_mm": 914.4,
            "enclosure_mm": [914.4, 914.4, 914.4],
        },
        {
            "name": "mv15",
            "max_kv": 1000.0,
            "equipment": "15 kV switchgear",
            "gap_mm": 152,
            "distance_mm": 914.4,
            "enclosure_mm": [1143, 762, 762],
        },
    ],
    "max_arc_duration_s": 2.0,
    "danger_cal_cm2": 40.0,
    "ppe_cal_cm2": 8.0,
    "include_lv": True,
    "min_kv": 0.208,
}
PPE = ((1.2, 0), (4.0, 1), (8.0, 2), (25.0, 3), (40.0, 4))  # (arc rating cal/cm^2, NFPA 70E category)
TABLE_COLUMNS = [
    "Location",
    "kV",
    "Bolted fault (kA)",
    "Arcing (kA)",
    "Cleared by",
    "Time (s)",
    "Energy (cal/cm2)",
    "Boundary (mm)",
    "PPE",
]

# ------------------------------------------------------------------------------- IEEE 1584-2018, VCB only
# Table 1: k1..k10 of the intermediate average arcing current
K_IARC = {
    0.6: (-0.04287, 1.035, -0.083, 0.0, 0.0, -4.783e-09, 1.962e-06, -0.000229, 0.003141, 1.092),
    2.7: (0.0065, 1.001, -0.024, -1.557e-12, 4.556e-10, -4.186e-08, 8.346e-07, 5.482e-05, -0.003191, 0.9729),
    14.3: (0.005795, 1.015, -0.011, -1.557e-12, 4.556e-10, -4.186e-08, 8.346e-07, 5.482e-05, -0.003191, 0.9729),
}
# Table 3: k1..k13 of incident energy / arc-flash boundary
K_E = {
    0.6: (0.753364, 0.566, 1.752636, 0.0, 0.0, -4.783e-09, 1.962e-06, -0.000229, 0.003141, 1.092, 0.0, -1.598, 0.957),
    2.7: (
        2.40021,
        0.165,
        0.354202,
        -1.557e-12,
        4.556e-10,
        -4.186e-08,
        8.346e-07,
        5.482e-05,
        -0.003191,
        0.9729,
        0.0,
        -1.569,
        0.9778,
    ),
    14.3: (
        3.825917,
        0.11,
        -0.999749,
        -1.557e-12,
        4.556e-10,
        -4.186e-08,
        8.346e-07,
        5.482e-05,
        -0.003191,
        0.9729,
        0.0,
        -1.568,
        0.99,
    ),
}
VARCF = (0.0, -1.4269e-06, 8.3137e-05, -0.0019382, 0.022366, -0.12645, 0.30226)  # Table 2, Voc^6 .. Voc^0
CF_TYPICAL = (-0.000302, 0.03441, 0.4325)  # Table 7, typical enclosure: b1 EES^2 + b2 EES + b3


def iarc_intermediate(voc_level: float, ibf_ka: float, gap_mm: float) -> float:
    """Eq. 1: average arcing current (kA) at 0.6, 2.7 or 14.3 kV."""
    k = K_IARC[voc_level]
    base = 10 ** (k[0] + k[1] * math.log10(ibf_ka) + k[2] * math.log10(gap_mm))
    poly = sum(c * ibf_ka**p for c, p in zip(k[3:10], (6, 5, 4, 3, 2, 1, 0), strict=True))
    return base * poly


def _interp(v600: float, v2700: float, v14300: float, voc: float) -> float:
    """Eq. 16-18 / 19-24: value at ``voc`` (kV, above 0.6) from the three intermediate values."""
    v1 = (v2700 - v600) / 2.1 * (voc - 2.7) + v2700
    v2 = (v14300 - v2700) / 11.6 * (voc - 14.3) + v14300
    if voc > 2.7:
        return v2
    return v1 * (2.7 - voc) / 2.1 + v2 * (voc - 0.6) / 2.1


def iarc_final(voc: float, ibf_ka: float, i600: float, i2700: float, i14300: float) -> float:
    if voc > 0.6:
        return _interp(i600, i2700, i14300, voc)
    # Eq. 25
    return 1.0 / math.sqrt((0.6 / voc) ** 2 * (1.0 / i600**2 - (0.6**2 - voc**2) / (0.6**2 * ibf_ka**2)))


def var_cf(voc: float) -> float:
    return sum(c * voc**p for c, p in zip(VARCF, (6, 5, 4, 3, 2, 1, 0), strict=True))


def enclosure_cf(voc: float, height_mm: float, width_mm: float) -> float:
    """Tables 6-7: correction factor of a typical (not shallow) VCB enclosure."""

    def dim(mm: float) -> float:
        if mm < 508:
            return 20.0
        if mm <= 660.4:
            return 0.03937 * mm
        return 0.03937 * (660.4 + (min(mm, 1244.6) - 660.4) * ((voc + 4) / 20))

    ees = (dim(height_mm) + dim(width_mm)) / 2
    b1, b2, b3 = CF_TYPICAL
    return b1 * ees**2 + b2 * ees + b3


def _exponent(k: tuple[float, ...], gap: float, ibf: float, iarc_v: float, iarc: float, cf: float) -> float:
    """The part of Eq. 3-10 that does not depend on arc duration or working distance."""
    poly = sum(c * ibf**p for c, p in zip(k[3:10], (7, 6, 5, 4, 3, 2, 1), strict=True))
    return (
        k[0]
        + k[1] * math.log10(gap)
        + k[2] * iarc_v / poly
        + k[10] * math.log10(ibf)
        + k[12] * math.log10(iarc)
        + math.log10(1 / cf)
    )


def incident_energy(
    voc: float, ibf: float, gap: float, dist: float, t_ms: float, cf: float, inter: dict[float, float], iarc: float
) -> tuple[float, float]:
    """(incident energy J/cm^2, arc-flash boundary mm) for one arcing current (``inter``: intermediate currents)."""

    def at(level: float, iarc_term: float, iarc_v: float) -> tuple[float, float]:
        k = K_E[level]
        x = _exponent(k, gap, ibf, iarc_v, iarc_term, cf)
        e = 12.552 / 50 * t_ms * 10 ** (x + k[11] * math.log10(dist))
        afb = 10 ** ((x - math.log10(20 / t_ms)) / -k[11])
        return e, afb

    if voc <= 0.6:  # Eq. 6 and 10: the final arcing current in the k13 term
        return at(0.6, iarc, inter[0.6])
    vals = {lv: at(lv, inter[lv], inter[lv]) for lv in (0.6, 2.7, 14.3)}
    e = _interp(vals[0.6][0], vals[2.7][0], vals[14.3][0], voc)
    afb = _interp(vals[0.6][1], vals[2.7][1], vals[14.3][1], voc)
    return e, afb


def ieee1584(
    voc: float, ibf: float, gap: float, dist: float, enclosure: list[float], clear_s: Any, max_s: float
) -> dict[str, Any]:
    """Full and reduced arcing current, each with its own clearing time (``clear_s(iarc_A) -> s``); the larger
    energy wins. Energy in cal/cm^2."""
    out_of_range = False
    if voc > 15.0:
        voc, out_of_range = 15.0, True
    lo, hi = (0.5, 106.0) if voc <= 0.6 else (0.2, 65.0)
    if not lo <= ibf <= hi:
        ibf, out_of_range = min(max(ibf, lo), hi), True
    inter = {lv: iarc_intermediate(lv, ibf, gap) for lv in (0.6, 2.7, 14.3)}
    iarc = iarc_final(voc, ibf, inter[0.6], inter[2.7], inter[14.3])
    red = 1 - 0.5 * var_cf(voc)
    cf = enclosure_cf(voc, enclosure[0], enclosure[1])
    best: dict[str, Any] | None = None
    for case, factor in (("full", 1.0), ("reduced", red)):
        ia = iarc * factor
        t = clear_s(ia * 1000)
        capped = not math.isfinite(t) or t > max_s
        t_used = max_s if capped else max(t, 1e-3)
        e, afb = incident_energy(voc, ibf, gap, dist, t_used * 1000, cf, {k: v * factor for k, v in inter.items()}, ia)
        cand = {
            "case": case,
            "iarc_ka": ia,
            "t_s": t_used,
            "two_second": capped,
            "not_cleared": not math.isfinite(t),
            "e_cal": e / 4.184,
            "afb_mm": afb,
        }
        if best is None or cand["e_cal"] > best["e_cal"]:
            best = cand
    if best is None:  # pragma: no cover - the loop always runs
        raise RuntimeError("no arc case")
    best.update(iarc_full_ka=iarc, cf=cf, var_cf=var_cf(voc), out_of_range=out_of_range)
    return best


def ppe_category(e_cal: float) -> int | str:
    for rating, cat in PPE:
        if e_cal <= rating:
            return cat
    return "danger"


def config(options: dict[str, Any]) -> dict[str, Any]:
    cfg = {**DEFAULTS, **(load_defaults().get("arc_flash") or {})}
    cfg.update({k: v for k, v in options.items() if k in DEFAULTS and v is not None})
    return cfg


def _class(cfg: dict[str, Any], kv_ll: float) -> dict[str, Any]:
    for c in sorted(cfg["classes"], key=lambda c: c["max_kv"]):
        if kv_ll <= float(c["max_kv"]) + 1e-9:
            return c
    return cfg["classes"][-1]


# ------------------------------------------------------------------------------------------------------ run
def run(feeder: Feeder, engine: Engine, options: dict[str, Any], limits: dict[str, float]) -> dict[str, Any]:
    cfg = config(options)
    model = build_model(feeder, engine, options, tcc_config(options))
    devs = model.devices
    max_s = float(cfg["max_arc_duration_s"])
    mv_ln = feeder.kvll / SQRT3
    roots = sorted(
        (d for d in devs.values() if d.parent is None),
        key=lambda d: feeder.order.index(d.up_node) if d.up_node in feeder.order else 1 << 30,
    )
    head_dev = roots[0] if roots else None
    used_classes: set[str] = set()
    fallback_used = False
    results: dict[str, dict[str, Any]] = {}
    for n, cov in model.cover.items():
        bus = (model.node_bus.get(n) or "").lower()
        bf = model.faults.get(bus)
        if bf is None:
            continue
        three = bf.i3 > 0
        single = not three and bf.ill <= 0
        if three or bf.ill > 0:
            voc, ibf = bf.kv_ln * SQRT3, (bf.i3 if three else bf.ill) / 1000
        else:  # single-phase bus: the system voltage on a medium-voltage lateral, the winding voltage behind a 1P unit
            voc = bf.kv_ln * SQRT3 if abs(bf.kv_ln - mv_ln) <= 0.05 * mv_ln else bf.kv_ln
            ibf = bf.ilg / 1000
        if voc < float(cfg["min_kv"]) or ibf <= 0:
            continue
        if voc <= 0.6 and not cfg["include_lv"]:
            continue
        dv: PDev | None = devs.get(cov) if cov else None
        if dv is None:
            dv = head_dev
            fallback_used = fallback_used or dv is not None
        cls = _class(cfg, voc)
        used_classes.add(cls["name"])
        gap = float(options.get("gap_mm") or cls["gap_mm"])
        dist = float(options.get("working_distance_mm") or cls["distance_mm"])
        ratio = bf.kv_ln / dv.kv_ln if dv is not None and dv.kv_ln > 0 else 1.0

        def clear_s(amps: float, dv: PDev | None = dv, ratio: float = ratio) -> float:
            return dv.curve.time(amps * ratio) if dv is not None else math.inf

        r = ieee1584(voc, ibf, gap, dist, list(cls["enclosure_mm"]), clear_s, max_s)
        r.update(
            node=n,
            kv_ll=voc,
            ibf_ka=ibf,
            cleared_by=dv.uid if dv else None,
            single_phase=single,
            cls=cls["name"],
            ppe=ppe_category(r["e_cal"]),
        )
        results[n] = r

    for name in sorted(used_classes):
        c = next(x for x in cfg["classes"] if x["name"] == name)
        feeder.assume(
            "arc_flash",
            f"{name}.equipment",
            {
                "electrode": cfg["electrode"],
                "gap_mm": c["gap_mm"],
                "working_distance_mm": c["distance_mm"],
                "enclosure_mm": c["enclosure_mm"],
            },
            "arc_flash.classes",
            f"equipment geometry is not in the data: IEEE 1584-2018 typical values for {c['equipment']}",
        )
    if fallback_used and head_dev is not None:
        feeder.assume(
            "arc_flash",
            "source_protection",
            head_dev.uid,
            "arc_flash.source_protection",
            "the protection on the source side of the feeder head is not in the data; the feeder's first "
            "device is assumed to clear faults above it",
        )

    danger, ppe_lim = float(cfg["danger_cal_cm2"]), float(cfg["ppe_cal_cm2"])
    ordered = sorted(results.values(), key=lambda r: -r["e_cal"])
    findings = []
    over40 = [r for r in ordered if r["e_cal"] > danger]
    over8 = [r for r in ordered if ppe_lim < r["e_cal"] <= danger]

    def msg(r: dict[str, Any]) -> str:
        how = "does not see the arc" if r["not_cleared"] else f"clears in {r['t_s']:.3f} s"
        return (
            f"Node {r['node']} ({r['kv_ll']:.3g} kV): {r['e_cal']:.1f} cal/cm2 at {r['ibf_ka']:.2f} kA bolted; "
            f"{r['cleared_by'] or 'no device'} {how}" + (" (2-second rule)" if r["two_second"] else "")
        )

    for r in over40[:200]:
        findings.append(
            finding(
                "STUDY-AF-001",
                "error",
                "Arc-flash energy above 40 cal/cm2",
                msg(r) + "; no PPE category applies",
                feeder.code,
                [f"node:{r['node']}"],
                value=round(r["e_cal"], 2),
                limit=danger,
                suggestion="De-energise before work, or clear faster (lower the upstream time dial, add an "
                "instantaneous element or a maintenance switch)",
            )
        )
    for r in over8[:200]:
        findings.append(
            finding(
                "STUDY-AF-002",
                "warning",
                "Arc-flash PPE category 3 or 4 needed",
                msg(r) + f"; PPE category {r['ppe']}",
                feeder.code,
                [f"node:{r['node']}"],
                value=round(r["e_cal"], 2),
                limit=ppe_lim,
                suggestion="Faster clearing upstream lowers the energy in proportion to the time",
            )
        )

    rows = []
    for r in ordered[:30]:
        mk = marker(feeder, f"node:{r['node']}", "worst", "")
        rows.append(
            {
                "cells": [
                    r["node"],
                    round(r["kv_ll"], 3),
                    round(r["ibf_ka"], 2),
                    round(r["iarc_ka"], 2),
                    r["cleared_by"],
                    round(r["t_s"], 3),
                    round(r["e_cal"], 2),
                    round(r["afb_mm"]),
                    str(r["ppe"]),
                ],
                "ref": f"node:{r['node']}",
                "lonlat": mk["geometry"]["coordinates"] if mk else None,
            }
        )

    def label(r: dict[str, Any]) -> str:
        return f"{r['e_cal']:.1f} cal/cm2, PPE {r['ppe']}"

    values = [{"id": f"node:{n}", "value": round(r["e_cal"], 2), "label": label(r)} for n, r in results.items()]
    values += [
        {
            "id": f"section:{sid}",
            "value": round(results[s.downstream]["e_cal"], 2),
            "label": label(results[s.downstream]),
        }
        for sid, s in feeder.sections.items()
        if s.downstream in results and s.energised
    ]
    by_device = {}
    for u, dv in sorted(devs.items()):
        r = results.get(dv.up_node)
        if r is None:
            continue
        values.append({"id": u, "value": round(r["e_cal"], 2), "label": label(r)})
        by_device[u] = _row(r)
    marks = [marker(feeder, f"node:{r['node']}", "worst", f"{r['e_cal']:.1f} cal/cm2") for r in ordered[:1]]
    marks += [marker(feeder, f"node:{r['node']}", "failing_device", f"{r['e_cal']:.0f} cal/cm2") for r in over40[:100]]

    mv = [r for r in results.values() if r["kv_ll"] > 1.0]
    lv = [r for r in results.values() if r["kv_ll"] <= 1.0]
    top = ordered[0] if ordered else None
    counts: dict[str, int] = {}
    for r in results.values():
        counts[str(r["ppe"])] = counts.get(str(r["ppe"]), 0) + 1
    summary = {
        "locations": len(results),
        "max_incident_energy_cal_cm2": round(top["e_cal"], 2) if top else None,
        "max_location": f"node:{top['node']}" if top else None,
        "max_cleared_by": top["cleared_by"] if top else None,
        "max_clearing_s": round(top["t_s"], 3) if top else None,
        "locations_over_40": len(over40),
        "locations_over_8": len(over8) + len(over40),
        "max_boundary_mm": round(max((r["afb_mm"] for r in results.values()), default=0)),
        "mv_max_cal_cm2": round(max((r["e_cal"] for r in mv), default=0), 2),
        "lv_max_cal_cm2": round(max((r["e_cal"] for r in lv), default=0), 2) if lv else None,
        "two_second_rule": sum(1 for r in results.values() if r["two_second"]),
        "not_cleared": sum(1 for r in results.values() if r["not_cleared"]),
        "out_of_model_range": sum(1 for r in results.values() if r["out_of_range"]),
        "ppe_counts": dict(sorted(counts.items())),
        "model": f"IEEE 1584-2018 ({cfg['electrode']})",
    }
    return {
        "summary": summary,
        "violations": findings,
        "details": {
            "locations": [_row(r) for r in ordered[:200]],
            "devices": by_device,
            "classes": cfg["classes"],
            "max_arc_duration_s": max_s,
            "thresholds_cal_cm2": {"ppe": ppe_lim, "danger": danger},
        },
        "table": {"title": "Arc-flash locations (worst first)", "columns": TABLE_COLUMNS, "rows": rows},
        "recommendations": [],
        "overlays": {"arc_flash": {"values": values, "markers": [m for m in marks if m]}},
        "primary": "arc_flash",
        "level": 1.0,
    }


def _row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "node": r["node"],
        "kv_ll": round(r["kv_ll"], 3),
        "ibf_ka": round(r["ibf_ka"], 3),
        "iarc_ka": round(r["iarc_full_ka"], 3),
        "iarc_used_ka": round(r["iarc_ka"], 3),
        "case": r["case"],
        "cleared_by": r["cleared_by"],
        "clearing_s": round(r["t_s"], 4),
        "two_second_rule": r["two_second"],
        "not_cleared": r["not_cleared"],
        "incident_energy_cal_cm2": round(r["e_cal"], 3),
        "boundary_mm": round(r["afb_mm"]),
        "ppe_category": r["ppe"],
        "single_phase": r["single_phase"],
        "out_of_range": r["out_of_range"],
        "class": r["cls"],
    }
