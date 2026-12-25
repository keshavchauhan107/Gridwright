"""``losses_energy``: energy delivered and lost over a day, and which sections lose the most.

24 hourly solves (``timeseries``); each hour's losses are read per section. The annual figure is the day x 365 and
is labelled as such: it is only as good as the daily shape.
"""

from __future__ import annotations

from typing import Any

from gridwright_study.core.engine import Engine, section_losses_kw
from gridwright_study.core.feeder import Feeder
from gridwright_study.core.overlay import marker
from gridwright_study.core.timeseries import load_shape


def run(
    feeder: Feeder,
    engine: Engine,
    options: dict[str, Any],
    limits: dict[str, float],
    profiles: dict[str, list[float]] | None,
) -> dict[str, Any]:
    shape = load_shape(feeder, options, profiles)
    per_section: dict[str, float] = {}

    snaps = []
    for h, mult in enumerate(shape):
        s = engine.solve(mult, hour=h)
        snaps.append(s)
        for sid, kw in section_losses_kw(engine).items():
            per_section[sid] = per_section.get(sid, 0.0) + kw  # kW for one hour = kWh
    load_kwh = sum(s.load_kw for s in snaps)
    loss_kwh = sum(s.losses_kw for s in snaps)
    source_kw = [s.source_kw for s in snaps]
    peak_h = max(range(24), key=lambda h: source_kw[h])
    min_h = min(range(24), key=lambda h: source_kw[h])
    vmins = [min((v for v in s.node_vmin_pu.values() if v > 0.05), default=0.0) for s in snaps]
    worst_v_h = min(range(24), key=lambda h: vmins[h])
    summary = {
        "energy_load_kwh": round(load_kwh, 1),
        "energy_losses_kwh": round(loss_kwh, 1),
        "losses_pct_energy": round(loss_kwh / load_kwh * 100, 3) if load_kwh else 0.0,
        "peak_hour": peak_h,
        "peak_kw": round(source_kw[peak_h], 1),
        "min_hour": min_h,
        "min_kw": round(source_kw[min_h], 1),
        "load_factor": round(sum(source_kw) / 24 / source_kw[peak_h], 3) if source_kw[peak_h] > 0 else None,
        "peak_losses_kw": round(snaps[peak_h].losses_kw, 2),
        "lowest_voltage_pu": round(vmins[worst_v_h], 5),
        "lowest_voltage_hour": worst_v_h,
        "annual_losses_mwh_estimate": round(loss_kwh * 365 / 1000, 1),
    }
    hourly = [
        {
            "hour": h,
            "load_kw": round(snaps[h].load_kw, 1),
            "source_kw": round(source_kw[h], 1),
            "losses_kw": round(snaps[h].losses_kw, 2),
            "min_voltage_pu": round(vmins[h], 5),
        }
        for h in range(24)
    ]

    ranked = sorted(per_section.items(), key=lambda kv: kv[1], reverse=True)
    rows = []
    for sid, kwh in ranked[:25]:
        sec = feeder.sections[sid]
        cond = next((d.get("equipment_id") for d in sec.devices if d["type"] in ("cable", "overhead_line")), None)
        kind = "transformer" if any(d["type"] == "transformer" for d in sec.devices) else (cond or "")
        mk = marker(feeder, f"section:{sid}", "worst", "")
        rows.append(
            {
                "cells": [sid, round(kwh, 1), round(kwh / loss_kwh * 100, 1) if loss_kwh else 0, kind],
                "ref": f"section:{sid}",
                "lonlat": mk["geometry"]["coordinates"] if mk else None,
            }
        )
    top = ranked[0] if ranked else None
    marks = [marker(feeder, f"section:{top[0]}", "worst", f"{top[1]:.0f} kWh/day lost")] if top else []
    return {
        "summary": summary,
        "violations": [],
        "details": {
            "hourly": hourly,
            "shape": shape,
            "sections_kwh": {k: round(v, 2) for k, v in ranked[:200]},
        },
        "table": {
            "title": "Sections with the most energy losses (per day)",
            "columns": ["Section", "Losses (kWh/day)", "Share (%)", "Element"],
            "rows": rows,
        },
        "recommendations": [],
        "overlays": {
            "losses": {
                "values": [
                    {"id": f"section:{k}", "value": round(v, 2), "label": f"{v:.1f} kWh/day"}
                    for k, v in ranked
                    if v > 0
                ],
                "markers": [m for m in marks if m],
            }
        },
        "primary": "losses",
        "level": 1.0,
        "hourly_snaps": snaps,
    }
