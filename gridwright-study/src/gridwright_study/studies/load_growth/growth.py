"""Load growth sweep: solve at each load factor, record the figures and the first factor each rule is broken at."""

from __future__ import annotations

from typing import Any

from gridwright_study.core.engine import Engine, Snapshot
from gridwright_study.core.feeder import Feeder
from gridwright_study.core.overlay import build as build_overlays
from gridwright_study.core.violations import check, count_by_rule


def run(
    engine: Engine,
    feeder: Feeder,
    options: dict[str, Any],
    limits: dict[str, float],
    node_kw: dict[str, float],
    study_id: str,
    base_at_peak: Snapshot | None,
) -> dict[str, Any]:
    """{details, overlays (key -> overlay), snaps}; the overlays show the first factor with a violation."""
    factors = [float(x) for x in options.get("factors") or [round(1 + 0.1 * i, 2) for i in range(11)]]
    curve, first_bind = [], {}
    snaps: list[Snapshot] = []
    shown: Snapshot | None = None
    shown_f = factors[0]
    for fct in factors:
        s = engine.solve(fct)
        counts = count_by_rule(check(s, feeder, limits, fct, node_kw))
        m = s.metrics()
        curve.append(
            {
                "factor": fct,
                "min_voltage_pu": m.get("min_voltage_pu"),
                "max_line_loading_pct": m.get("max_line_loading_pct"),
                "max_transformer_loading_pct": m.get("max_transformer_loading_pct"),
                "losses_kw": m["losses_kw"],
                "violations": counts,
            }
        )
        for rule in counts:
            first_bind.setdefault(rule, fct)
        if counts and shown is None:
            shown, shown_f = s, fct
        snaps.append(s)
    if shown is None:
        shown, shown_f = engine.solve(factors[-1]), factors[-1]
    overlays = {
        f"{name}@{shown_f:g}": ov
        for name, ov in build_overlays(study_id, feeder, shown_f, shown, base_at_peak, [], limits).items()
    }
    return {"details": {"curve": curve, "first_binding_factor": first_bind}, "overlays": overlays, "snaps": snaps}
