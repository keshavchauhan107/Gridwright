"""Limits -> findings in the platform's ``Finding`` shape (rule ids ``STUDY-*``).

The main app's findings panel shows these unchanged: ``rule_id, severity, title, message, feeder_code,
element_ids, suggestion``. Extra keys (``value``, ``limit``, ``level``) are ignored by the platform.
"""

from __future__ import annotations

from typing import Any

from gridwright_study.core.engine import Snapshot
from gridwright_study.core.feeder import Feeder

MAX_PER_RULE = 200


def finding(
    rule: str,
    severity: str,
    title: str,
    message: str,
    feeder: str,
    ids: list[str],
    *,
    suggestion: str | None = None,
    value: float | None = None,
    limit: float | None = None,
    level: float | None = None,
    place: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "rule_id": rule,
        "severity": severity,
        "title": title,
        "message": message,
        "feeder_code": feeder,
        "element_ids": ids,
    }
    if suggestion:
        out["suggestion"] = suggestion
    if value is not None:
        out["value"] = round(value, 4)
    if limit is not None:
        out["limit"] = limit
    if level is not None:
        out["level"] = level
    if place is not None:
        out["place"] = place
    return out


def _check_sites(snap: Snapshot, code: str, limits: dict[str, float], level: float, tag: str) -> list[dict[str, Any]]:
    """Limits at the end of the new lines a scenario added to places away from the network."""
    out = []
    vmin, vmax, lmax = limits["vmin_pu"], limits["vmax_pu"], limits["line_loading_max_pct"]
    for s in snap.sites.values():
        ids, km = [f"node:{s['node']}"], f"{s['length_m'] / 1000:.2f} km line from {s['node']}"
        if 0.05 < s["v_min_pu"] < vmin:
            text = f"{s['label']}, at the end of the new {km}, is at {s['v_min_pu']:.4f} pu, below {vmin:g} pu{tag}"
            fix = "Use a larger conductor, a nearer connection point or a regulator"
            out.append(finding("STUDY-PF-001", "error", "Undervoltage", text, code, ids, suggestion=fix,
                               value=s["v_min_pu"], limit=vmin, level=level, place=s["label"]))  # fmt: skip
        if s["v_max_pu"] > vmax:
            text = f"{s['label']}, at the end of the new {km}, is at {s['v_max_pu']:.4f} pu, above {vmax:g} pu{tag}"
            fix = "Limit export, enable volt-var on inverters, or use a larger conductor"
            out.append(finding("STUDY-PF-002", "error", "Overvoltage", text, code, ids, suggestion=fix,
                               value=s["v_max_pu"], limit=vmax, level=level, place=s["label"]))  # fmt: skip
        if s["loading_pct"] > lmax:
            text = (
                f"The new {km} to {s['label']} carries {s['current_a']:.0f} A, {s['loading_pct']:.0f}% of its "
                f"rating{tag}"
            )
            fix = "Use a larger conductor or split the load over two circuits"
            out.append(finding("STUDY-PF-003", "error", "Conductor overloaded", text, code, ids, suggestion=fix,
                               value=s["loading_pct"], limit=lmax, level=level, place=s["label"]))  # fmt: skip
    return out


def check(
    snap: Snapshot, feeder: Feeder, limits: dict[str, float], level: float, node_load_kw: dict[str, float] | None = None
) -> list[dict[str, Any]]:
    """Every limit violation of one solve. Sorted worst first inside each rule; capped per rule."""
    code = feeder.code
    tag = f" at {level:g}x load" if level != 1.0 else ""
    out: list[dict[str, Any]] = []
    if not snap.converged:
        out.append(
            finding(
                "STUDY-PF-005",
                "error",
                "Power flow did not converge",
                f"OpenDSS did not converge after {snap.iterations} iterations{tag}. The numbers of this "
                "solve are not reliable.",
                code,
                [],
                level=level,
                suggestion="Check for grossly overloaded transformers or missing impedance data",
            )
        )
    vmin, vmax = limits["vmin_pu"], limits["vmax_pu"]
    under = sorted((v, n) for n, v in snap.node_vmin_pu.items() if 0.05 < v < vmin)
    for v, n in under[:MAX_PER_RULE]:
        out.append(
            finding(
                "STUDY-PF-001",
                "error",
                "Undervoltage",
                f"Node {n} at {v:.4f} pu, below {vmin:g} pu{tag}",
                code,
                [f"node:{n}"],
                value=v,
                limit=vmin,
                level=level,
                suggestion="Reinforce the path, add a capacitor or regulator, or transfer load",
            )
        )
    over = sorted(((v, n) for n, v in snap.node_vmax_pu.items() if v > vmax), reverse=True)
    for v, n in over[:MAX_PER_RULE]:
        out.append(
            finding(
                "STUDY-PF-002",
                "error",
                "Overvoltage",
                f"Node {n} at {v:.4f} pu, above {vmax:g} pu{tag}",
                code,
                [f"node:{n}"],
                value=v,
                limit=vmax,
                level=level,
                suggestion="Limit export, enable volt-var on inverters, or lower the source set point",
            )
        )
    lmax = limits["line_loading_max_pct"]
    lines = sorted(((v, s) for s, v in snap.section_loading_pct.items() if v > lmax), reverse=True)
    for v, s in lines[:MAX_PER_RULE]:
        amps = snap.section_current_a.get(s, 0.0)
        out.append(
            finding(
                "STUDY-PF-003",
                "error",
                "Conductor overloaded",
                f"Section {s} carries {amps:.0f} A, {v:.0f}% of its rating{tag}",
                code,
                [f"section:{s}"],
                value=v,
                limit=lmax,
                level=level,
                suggestion="Use a larger conductor, add a parallel circuit or transfer load",
            )
        )
    tmax = limits["transformer_loading_max_pct"]
    trs = sorted(((v, t) for t, v in snap.transformer_loading_pct.items() if v > tmax), reverse=True)
    for v, t in trs[:MAX_PER_RULE]:
        out.append(
            finding(
                "STUDY-PF-004",
                "warning" if v < 120 else "error",
                "Transformer overloaded",
                f"{t.split(':', 1)[1]} loaded to {v:.0f}% of its rating{tag}",
                code,
                [t],
                value=v,
                limit=tmax,
                level=level,
                suggestion="Uprate the transformer or move load to a neighbouring one",
            )
        )
    bank = snap.substation_loading_pct
    if bank is not None and bank > tmax:
        out.append(
            finding(
                "STUDY-PF-004",
                "warning" if bank < 120 else "error",
                "Substation transformer overloaded",
                f"The substation transformer is loaded to {bank:.0f}% of its rating{tag}",
                code,
                [f"node:{feeder.head}"],
                value=bank,
                limit=tmax,
                level=level,
                suggestion="Move load to a neighbouring substation or add transformer capacity",
            )
        )
    out += _check_sites(snap, code, limits, level, tag)
    umax = limits["unbalance_max_pct"]
    unb = sorted(((v, n) for n, v in snap.node_unbalance_pct.items() if v > umax), reverse=True)
    for v, n in unb[:MAX_PER_RULE]:
        out.append(
            finding(
                "STUDY-PF-006",
                "warning",
                "Voltage unbalance",
                f"Node {n} has a {v:.2f}% voltage unbalance factor (limit {umax:g}%){tag}",
                code,
                [f"node:{n}"],
                value=v,
                limit=umax,
                level=level,
                suggestion="Rebalance single-phase loads across phases",
            )
        )
    if snap.source_kw < -0.5:
        out.append(
            finding(
                "STUDY-DER-002",
                "warning",
                "Reverse power flow",
                f"{-snap.source_kw:.0f} kW flows back into the source{tag}",
                code,
                [f"node:{feeder.head}"],
                value=-snap.source_kw,
                limit=0,
                level=level,
                suggestion="Check protection and regulator settings for reverse flow, or limit export",
            )
        )
    if snap.dead_nodes:
        lost = sum((node_load_kw or {}).get(n, 0.0) for n in snap.dead_nodes)
        out.append(
            finding(
                "STUDY-REL-001",
                "error",
                "Load not supplied",
                f"{len(snap.dead_nodes)} nodes lost supply ({lost:.0f} kW of load){tag}",
                code,
                [f"node:{n}" for n in snap.dead_nodes[:MAX_PER_RULE]],
                value=lost,
                level=level,
                suggestion="Close a tie switch to backfeed the lost part",
            )
        )
    return out


def key(f: dict[str, Any]) -> tuple[str, tuple[str, ...], float | None, str | None]:
    return f["rule_id"], tuple(f["element_ids"]), f.get("level"), f.get("place")


def diff(
    base: list[dict[str, Any]], scenario: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(new in scenario, cleared by scenario)."""
    b = {key(f) for f in base}
    s = {key(f) for f in scenario}
    return [f for f in scenario if key(f) not in b], [f for f in base if key(f) not in s]


def count_by_rule(findings: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for f in findings:
        out[f["rule_id"]] = out.get(f["rule_id"], 0) + 1
    return out
