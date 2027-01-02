"""A scenario's ``sweep``: one field of one edit stepped through several values, each solved on its own circuit, and the
first value at which each limit is newly broken. Not a study type: it comes with any what-if (``docs/scenario-dsl.md``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from gridwright_study.core.engine import Engine
from gridwright_study.core.feeder import Feeder
from gridwright_study.core.violations import check, count_by_rule, diff
from gridwright_study.model import Scenario
from gridwright_study.studies.powerflow import node_load_kw

UNITS = {"kw": "kW", "kwh": "kWh", "kva": "kVA", "kvar": "kvar", "mva_sc3": "MVA", "mva_sc1": "MVA", "pu": "pu"}
LOWEST = ("min_voltage_pu",)  # worst over the load levels = the lowest; for the others the highest
HIGHEST = (
    "max_voltage_pu",
    "max_line_loading_pct",
    "max_transformer_loading_pct",
    "substation_transformer_loading_pct",
    "reverse_flow_kw",
)
AT_FIRST_LEVEL = ("losses_kw", "losses_pct", "load_kw", "source_kw", "source_kvar", "source_pf")


def run(
    scenario: Scenario,
    circuit: Callable[[Scenario], Engine],
    feeder: Feeder,
    levels: list[float],
    limits: dict[str, float],
    base_findings: list[dict[str, Any]],
) -> dict[str, Any]:
    """``circuit(scenario)`` compiles a new circuit with the scenario applied. Returns the details of the sweep."""
    sweep = scenario.sweep
    if sweep is None:
        raise ValueError("the scenario has no sweep")
    rows: list[dict[str, Any]] = []
    first_break: dict[str, float] = {}
    titles: dict[str, str] = {}
    for value in sweep.values:
        engine = circuit(scenario.at(value))
        node_kw = node_load_kw(engine)
        row: dict[str, Any] = {"value": value, "converged": True}
        found: list[dict[str, Any]] = []
        for k, lv in enumerate(levels):
            snap = engine.solve(lv)
            m = snap.metrics()
            row["converged"] = row["converged"] and snap.converged
            found += check(snap, feeder, limits, lv, node_kw)
            for name in LOWEST + HIGHEST:
                if m.get(name) is not None:
                    pick = min if name in LOWEST else max
                    row[name] = pick(row[name], m[name]) if name in row else m[name]
            if k == 0:
                row.update({name: m[name] for name in AT_FIRST_LEVEL if name in m})
        new, _ = diff(base_findings, found)
        row["violations"] = len(found)
        row["violations_new"] = count_by_rule(new)
        for rule in row["violations_new"]:
            first_break.setdefault(rule, value)
        titles.update({f["rule_id"]: f["title"] for f in new})
        rows.append(row)
    clean = [r["value"] for r in rows if r["converged"] and not r["violations_new"]]
    return {
        "edit": sweep.edit,
        "op": scenario.edits[sweep.edit].op,
        "field": sweep.field,
        "unit": UNITS.get(sweep.field, ""),
        "levels": levels,
        "rows": rows,
        "first_break": first_break,
        "titles": titles,
        "largest_without_new_violation": max(clean) if clean else None,
    }


def table(details: dict[str, Any]) -> dict[str, Any]:
    """The sweep as the study's table."""
    unit = f" ({details['unit']})" if details["unit"] else ""
    return {
        "title": f"{details['op']}: {details['field']} stepped through {len(details['rows'])} values",
        "columns": [
            f"{details['field']}{unit}",
            "Lowest voltage (pu)",
            "Highest voltage (pu)",
            "Line loading (%)",
            "Losses (kW)",
            "New violations",
        ],
        "rows": [
            {
                "cells": [
                    r["value"],
                    r.get("min_voltage_pu"),
                    r.get("max_voltage_pu"),
                    r.get("max_line_loading_pct"),
                    r.get("losses_kw"),
                    ", ".join(f"{k} x{n}" for k, n in r["violations_new"].items()) or "none",
                ]
            }
            for r in details["rows"]
        ],
    }
