"""When PV causes overvoltage: does volt-var fix it, and what is the largest export at the same node that does not
break the limit? Every answer is checked with real solves on a freshly compiled circuit."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from gridwright_study.model import Control, Edit, Scenario, StudyRequest


def pv_limit_search(
    req: StudyRequest,
    scenario: Scenario,
    levels: list[float],
    limits: dict[str, float],
    fresh: Callable[[StudyRequest], Any],
    apply: Callable[..., Any],
) -> list[dict[str, Any]]:
    """``fresh(req)`` compiles a new circuit, ``apply(engine, req, scenario)`` applies a scenario (the runner's)."""
    recs: list[dict[str, Any]] = []
    for idx, edit in enumerate(scenario.edits):
        if edit.op != "add_der" or edit.kind != "pv" or not edit.kw:
            continue

        def vmax_with(e: Edit, idx: int = idx) -> float:
            edits = list(scenario.edits)
            edits[idx] = e
            _, eng = fresh(req)
            apply(eng, req, Scenario(name=scenario.name, edits=edits, load_levels=levels))
            return max(max(eng.solve(lv).node_vmax_pu.values(), default=0.0) for lv in levels)

        limit = limits["vmax_pu"]
        if vmax_with(edit) <= limit:
            continue
        mode = edit.control.mode if edit.control else "fixed_pf"
        if mode != "volt_var":
            vv = edit.model_copy(update={"control": Control(mode="volt_var")})
            v = vmax_with(vv)
            if v <= limit:
                recs.append(
                    {
                        "title": f"Enable volt-var control on the {edit.kw:g} kW PV",
                        "rank": len(recs) + 1,
                        "effect": {"max_voltage_pu": round(v, 5)},
                        "scenario": {
                            "name": f"{scenario.name or 'scenario'} + volt-var",
                            "edits": [vv.model_dump(exclude_none=True)],
                        },
                    }
                )
        lo, hi = 0.0, float(edit.kw)
        for _ in range(8):
            mid = (lo + hi) / 2
            if vmax_with(edit.model_copy(update={"kw": mid})) <= limit:
                lo = mid
            else:
                hi = mid
        step = 10.0 if edit.kw >= 200 else 1.0
        best = int(lo // step * step)
        if best > 0:
            capped = edit.model_copy(update={"kw": float(best)})
            v = vmax_with(capped)
            recs.append(
                {
                    "title": f"Limit PV export to {best} kW at the same point",
                    "rank": len(recs) + 1,
                    "effect": {"max_voltage_pu": round(v, 5), "kw": best},
                    "scenario": {"name": f"PV {best} kW", "edits": [capped.model_dump(exclude_none=True)]},
                }
            )
    return recs
