"""Compact view of a StudyResult for language models (tool results are capped at a few thousand characters)."""

from __future__ import annotations

from typing import Any

KEEP = (
    "min_voltage_pu",
    "min_voltage_node",
    "max_voltage_pu",
    "max_voltage_node",
    "max_line_loading_pct",
    "max_line_loading_section",
    "max_transformer_loading_pct",
    "max_transformer_loading_device",
    "substation_transformer_loading_pct",
    "losses_kw",
    "losses_pct",
    "load_kw",
    "load_kvar",
    "load_pf",
    "source_kw",
    "source_kvar",
    "source_pf",
    "reverse_flow_kw",
    "der_kw",
    "violations",
    "converged",
)


def _pick(m: dict[str, Any] | None) -> dict[str, Any] | None:
    return {k: m[k] for k in KEEP if m and k in m} if m else None


def _find(fs: list[dict[str, Any]] | None, n: int) -> list[dict[str, Any]]:
    return [
        {"rule_id": f["rule_id"], "message": f["message"], "element_ids": f["element_ids"][:3]} for f in (fs or [])[:n]
    ]


def digest(result: dict[str, Any], top: int = 5) -> dict[str, Any]:
    if result.get("status") != "done":
        return {k: result.get(k) for k in ("study_id", "status", "progress", "error", "error_code") if result.get(k)}
    out: dict[str, Any] = {
        "study_id": result["study_id"],
        "status": "done",
        "feeder": result.get("feeder"),
        "study_types": result.get("study_types"),
        "levels": result.get("levels"),
        "summary": _pick(result.get("summary")),
    }
    for key in ("input_revision", "created", "rerun_of", "capacity"):
        if key in result:
            out[key] = result[key]
    if "delta" in result:
        out["scenario_name"] = result.get("scenario_name")
        out["base"] = _pick(result.get("base"))
        out["delta"] = {k: v for k, v in result["delta"].items() if k in KEEP}
        out["resolved"] = [
            {k: v for k, v in r.items() if k not in ("nodes", "elements")} for r in result.get("resolved", [])
        ]
        out["violations_new"] = _find(result.get("violations_new"), top)
        out["violations_cleared_count"] = len(result.get("violations_cleared") or [])
        lv = result.get("by_level") or {}
        if len(lv) > 1:
            out["by_level"] = {
                k: {
                    "scenario": _pick(v.get("scenario")),
                    "delta": {kk: vv for kk, vv in (v.get("delta") or {}).items() if kk in KEEP},
                }
                for k, v in lv.items()
            }
    else:
        lv = result.get("by_level") or {}
        if len(lv) > 1:
            out["by_level"] = {k: _pick(v) for k, v in lv.items()}
    out["violations_by_rule"] = result.get("violations_by_rule")
    out["violations_top"] = _find(result.get("violations"), top)
    if warnings := (result.get("diagnostics") or {}).get("warnings"):
        out["warnings"] = warnings
    if other := result.get("compared_with"):
        out["compared_with"] = {
            **{k: other.get(k) for k in ("study_id", "scenario_name", "same_network")},
            "by_level": {
                k: {"other": _pick(v["other"]), "delta": {kk: vv for kk, vv in v["delta"].items() if kk in KEEP}}
                for k, v in other["by_level"].items()
            },
            "violations_new": _find(other["violations_new"], top),
            "violations_cleared_count": len(other["violations_cleared"]),
        }
    if sweep := (result.get("details") or {}).get("sweep"):
        shown = ("value", "min_voltage_pu", "max_voltage_pu", "max_line_loading_pct", "losses_kw", "violations_new")
        out["sweep"] = {
            **{k: sweep[k] for k in ("op", "field", "unit", "first_break", "titles", "largest_without_new_violation")},
            "rows": [{k: r.get(k) for k in shown} for r in sweep["rows"]],
        }
    if result.get("tables"):
        out["tables"] = result["tables"]["kinds"]
    if result.get("details", {}).get("load_growth"):
        g = result["details"]["load_growth"]
        out["load_growth"] = {
            "first_binding_factor": g["first_binding_factor"],
            "curve": [{k: c[k] for k in ("factor", "min_voltage_pu", "max_line_loading_pct")} for c in g["curve"]],
        }
    out["recommendations"] = [
        {"title": r["title"], "effect": r.get("effect")} for r in result.get("recommendations", [])
    ]
    out["worst"] = result.get("worst")
    out["overlays"] = sorted(result.get("overlays", {}))
    out["primary_overlay"] = result.get("primary_overlay")
    out["assumptions_count"] = len(result.get("assumptions") or [])
    out["assumption_fields"] = sorted({a["field"] for a in result.get("assumptions") or []})
    out["engine_converged"] = (result.get("engine") or {}).get("converged")
    return out
