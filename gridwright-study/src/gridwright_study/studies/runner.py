"""Study runner: one request in, one result (plus overlays and artifacts) out. Deterministic; no I/O here.

It compiles the feeder, solves the base case (``powerflow``), applies a scenario and compares (what-if),
and hands each other study type to its folder under ``gridwright_study.studies``.

Implemented (roadmap phase 1): ``powerflow``, ``load_growth``, ``der_impact`` and any scenario (what-if) with
``powerflow``. Other study types raise :class:`NotSupported` naming the phase they arrive in.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from gridwright_study import __version__
from gridwright_study.config import get_settings
from gridwright_study.core import multifeeder, tables
from gridwright_study.core.economics import price_recommendations
from gridwright_study.core.engine import Engine, Snapshot, engine_version
from gridwright_study.core.export import export_feeder
from gridwright_study.core.feeder import Assumption, Feeder, build_feeder
from gridwright_study.core.overlay import LEGENDS, custom, marker
from gridwright_study.core.overlay import build as build_overlays
from gridwright_study.core.revision import input_revision
from gridwright_study.core.scenario import Applied, Composer
from gridwright_study.core.violations import check, count_by_rule, diff
from gridwright_study.errors import InvalidRequest, NotSupported
from gridwright_study.model import IMPLEMENTED, PHASE2, PLANNED, Scenario, StudyRequest
from gridwright_study.studies import load_growth, sweep
from gridwright_study.studies.der_impact import pv_limit_search
from gridwright_study.studies.powerflow import delta, node_load_kw, worst
from gridwright_study.studies.powerflow.metrics import capacity


@dataclass
class Outcome:
    result: dict[str, Any]
    overlays: dict[str, dict[str, Any]] = field(default_factory=dict)  # "<name>@<level>" -> overlay
    artifacts: dict[str, str] = field(default_factory=dict)  # file name -> text
    tables: dict[str, dict[str, Any]] = field(default_factory=dict)  # "<kind>@<level>" -> rows (core/tables.py)


def _limits(req: StudyRequest) -> dict[str, float]:
    lim = get_settings().limits()
    lim.update({k: v for k, v in req.limits.model_dump().items() if v is not None})
    return lim


def _levels(req: StudyRequest) -> list[float]:
    if req.scenario and req.scenario.load_levels:
        return req.scenario.load_levels
    if req.options.get("load_levels"):
        return [float(x) for x in req.options["load_levels"]]
    if req.scenario and any(e.op == "add_der" for e in req.scenario.edits):
        return [1.0, 0.1]  # reverse flow and overvoltage show at light load
    return [1.0]


def _hz(value: object) -> float | None:
    """A requested frequency; None keeps the network's own."""
    return float(value) if value else None  # type: ignore[arg-type]


def _fresh(req: StudyRequest) -> tuple[Feeder, Engine]:
    feeder = build_feeder(req.network, req.equipment)
    freq = req.frequency_hz or _hz(req.options.get("frequency_hz"))
    engine = Engine(export_feeder(feeder, freq))
    engine.compile()
    return feeder, engine


def _apply(
    engine: Engine, req: StudyRequest, scenario: Scenario, pre_applied: dict[int, dict[str, Any]] | None = None
) -> tuple[Composer, list[Applied]]:
    engine.named_profiles = dict(req.profiles or {})
    comp = Composer(engine.export, req.equipment, engine, pre_applied)
    cmds, applied = comp.compose(scenario)
    for cmd in cmds:
        engine.command(cmd)
    engine.adopt_controls()
    return comp, applied


def _report_added(applied: list[Applied], snaps: dict[float, Snapshot]) -> None:
    """Per load level: voltage and loading at the end of new lines, and whether switched banks are in service."""
    for a in applied:
        for lv, s in snaps.items():
            site = next((x for x in s.sites.values() if x["index"] == a.index), None)
            if site and a.connection is not None:
                a.connection.setdefault("by_level", {})[f"{lv:g}"] = {
                    "voltage_pu": round(site["v_min_pu"], 5),
                    "loading_pct": round(site["loading_pct"], 2),
                    "losses_kw": round(site["losses_kw"], 3),
                }
            for name, on in s.banks_on.items():
                if f"capacitor.{name.lower()}" in a.elements:
                    a.state_by_level = {**(a.state_by_level or {}), f"{lv:g}": "on" if on else "off"}


def _compare(result: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
    """This study against a stored one (``compare_with``), at every load level both have."""
    if other.get("status") != "done":
        raise InvalidRequest(f"Study {other.get('study_id')} is {other.get('status')}, so it cannot be compared with")
    if other.get("feeder") != result["feeder"]:
        raise InvalidRequest(
            f"compare_with needs a study of the same feeder: {other.get('study_id')} is of {other.get('feeder')}, "
            f"not {result['feeder']}"
        )

    def figures(r: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {k: v.get("scenario", v) for k, v in (r.get("by_level") or {}).items()}

    mine, theirs = figures(result), figures(other)
    common = [k for k in mine if k in theirs]
    if not common:
        raise InvalidRequest(
            f"Study {other['study_id']} was solved at load levels {', '.join(theirs) or 'none'}, this one at "
            f"{', '.join(mine)}: give load_levels they share"
        )
    levels = {float(k) for k in common}
    new, cleared = diff(
        [f for f in other.get("violations") or [] if f.get("level") in levels],
        [f for f in result.get("violations") or [] if f.get("level") in levels],
    )
    return {
        "study_id": other["study_id"],
        "scenario_name": other.get("scenario_name"),
        "study_types": other.get("study_types"),
        "same_network": other.get("input_revision") == result["input_revision"],
        "by_level": {k: {"other": theirs[k], "delta": delta(theirs[k], mine[k])} for k in common},
        "violations_new": new[:50],
        "violations_cleared": cleared[:50],
    }


def _phase2(
    kind: str,
    req: StudyRequest,
    result: dict[str, Any],
    overlays: dict[str, dict[str, Any]],
    all_snaps: list[Snapshot],
    base_snaps: dict[float, Snapshot],
    levels: list[float],
    limits: dict[str, float],
    study_id: str,
    timings: dict[str, float],
    base_feeder: Feeder,
) -> str:
    """Run a phase-2 study on its own freshly compiled circuit (with the scenario, if any) and merge it in."""
    from gridwright_study.studies.arc_flash import arcflash
    from gridwright_study.studies.bess_siting import bess
    from gridwright_study.studies.capacitor_placement import placement
    from gridwright_study.studies.contingency_n1 import contingency
    from gridwright_study.studies.harmonics import harmonics
    from gridwright_study.studies.hosting_capacity import hosting
    from gridwright_study.studies.losses_energy import energy
    from gridwright_study.studies.microgrid_island import island
    from gridwright_study.studies.motor_starting import motor
    from gridwright_study.studies.protection_adequacy import protection
    from gridwright_study.studies.protection_coordination import coordination
    from gridwright_study.studies.reliability import reliability
    from gridwright_study.studies.unbalance import unbalance
    from gridwright_study.studies.voltage_regulation import regulation
    from gridwright_study.studies.yearly_energy import yearly

    t = time.perf_counter()
    feeder, engine = _fresh(req)
    if req.scenario is not None:
        _apply(engine, req, req.scenario)
    opts = dict(req.options)
    if kind == "protection_adequacy":
        peak = engine.solve(1.0)
        part = protection.run(feeder, engine, opts, limits, study_id, peak.device_current_a)
        level = 1.0
    elif kind == "capacitor_placement":
        part = placement.run(feeder, engine, opts, limits)
        level = part["peak"]
        final, base = part.pop("final_peak"), part.pop("base_peak")
        part.pop("peak")
        all_snaps.append(final)
        for name, ov in build_overlays(study_id, feeder, level, final, base, [], limits).items():
            if name in ("voltage", "delta_voltage", "delta_loading"):
                overlays[f"{name}@{level:g}"] = ov
    elif kind == "hosting_capacity":
        hl = [float(x) for x in opts.get("load_levels") or [0.1, 1.0]]
        part = hosting.run(feeder, engine, opts, limits, hl)
        level = hl[0]
    elif kind == "losses_energy":
        part = energy.run(feeder, engine, opts, limits, req.profiles)
        level = part.pop("level")
        all_snaps.extend(part.pop("hourly_snaps"))
    elif kind == "contingency_n1":
        part = contingency.run(feeder, engine, opts, limits, node_load_kw(engine))
        level = part.pop("level")
    elif kind == "voltage_regulation":
        part = regulation.run(feeder, engine, opts, limits, req.profiles)
        level = part.pop("level")
        before, after = part.pop("peak_snaps")
        all_snaps.append(after)
        for name, ov in build_overlays(study_id, feeder, level, after, before, [], limits).items():
            if name in ("voltage", "delta_voltage"):
                overlays[f"{name}@{level:g}"] = ov
    elif kind == "unbalance":
        part = unbalance.run(feeder, engine, opts, limits, req, _fresh)
        level = part.pop("level")
    elif kind == "harmonics":
        part = harmonics.run(feeder, engine, opts, limits)
        level = part.pop("level")
    elif kind == "reliability":
        extra = [
            (e.section, e.protection or "fuse")
            for e in (req.scenario.edits if req.scenario else [])
            if e.op == "add_protection" and e.section
        ]
        der = None
        if opts.get("islanding"):
            from gridwright_study.studies.microgrid_island import circuit_der

            der = circuit_der(engine)
        part = reliability.run(feeder, opts, node_load_kw(engine), extra, der=der)
        level = part.pop("level")
    elif kind == "motor_starting":
        part = motor.run(feeder, engine, opts, limits)
        level = part.pop("level")
    elif kind == "protection_coordination":
        part = coordination.run(feeder, engine, opts, limits)
        level = part.pop("level")
    elif kind == "arc_flash":
        part = arcflash.run(feeder, engine, opts, limits)
        level = part.pop("level")
    elif kind == "yearly_energy":
        part = yearly.run(feeder, engine, opts, limits, req.profiles)
        level = part.pop("level")
    elif kind == "microgrid_island":
        part = island.run(feeder, engine, opts, limits, req.profiles)
        level = part.pop("level")
    else:  # bess_siting
        part = bess.run(feeder, engine, opts, limits, req.profiles, node_load_kw(engine))
        level = part.pop("level")
        before, after = part.pop("peak_snaps")
        all_snaps.append(after)
        for name, ov in build_overlays(study_id, feeder, level, after, before, [], limits).items():
            if name in ("loading", "delta_loading", "delta_voltage"):
                overlays[f"{name}@{level:g}"] = ov
    for rec in part["recommendations"]:
        rec.setdefault("study_type", kind)
    price_recommendations(part["recommendations"], opts, feeder)  # cost / benefit (core/economics.py)
    for name, ov in part["overlays"].items():
        overlays[f"{name}@{level:g}"] = custom(study_id, feeder, name, level, ov["values"], ov["markers"])
    # the study's own numbers lead the summary; the power-flow figures stay under by_level
    result["summary"] = {
        **part["summary"],
        **{k: v for k, v in result.get("summary", {}).items() if k not in part["summary"]},
    }
    result["summary"]["violations"] = result["summary"].get("violations", 0) + len(part["violations"])
    result["violations"] = list(result.get("violations") or []) + part["violations"]
    vb = result.setdefault("violations_by_rule", {})
    key = "scenario" if "scenario" in vb else "base"
    for f in part["violations"]:
        vb.setdefault(key, {})[f["rule_id"]] = vb.get(key, {}).get(f["rule_id"], 0) + 1
    result["recommendations"] = list(result.get("recommendations") or []) + part["recommendations"]
    result.setdefault("details", {})[kind] = part["details"]
    base_feeder.assumptions.extend(feeder.assumptions)  # pickups, ratings: reported with the export's
    result["table"] = part["table"]
    timings[f"{kind}_s"] = round(time.perf_counter() - t, 3)
    return part["primary"]


def run(req: StudyRequest, study_id: str, reference: dict[str, Any] | None = None) -> Outcome:
    """``reference``: the stored result that ``req.compare_with`` names (the job loads it; there is no I/O here)."""
    t0 = time.perf_counter()
    if req.compare_with != "base" and reference is None:
        raise InvalidRequest(f"compare_with: the result of study {req.compare_with!r} was not given")
    kinds = req.kinds()
    for k in kinds:
        if k not in IMPLEMENTED:
            raise NotSupported(
                f"Study type {k!r} arrives in roadmap phase {PLANNED.get(k, '?')}", {"implemented": sorted(IMPLEMENTED)}
            )
    if "der_impact" in kinds and not (req.scenario and any(e.op == "add_der" for e in req.scenario.edits)):
        raise InvalidRequest("der_impact needs a scenario with an add_der edit")
    revision = input_revision(req.networks or req.network or {}, req.equipment, req.substation)
    merged = None
    if req.networks:  # several feeders of a substation: one network joined at the substation bus
        net, merged = multifeeder.merge(req.networks, req.equipment, req.substation)
        req = req.model_copy(update={"network": net, "equipment": merged["equipment"], "networks": None})
    limits = _limits(req)
    levels = _levels(req)
    feeder, engine = _fresh(req)
    if merged:
        feeder.assumptions.extend(Assumption(**a) for a in merged["assumptions"])
    timings = {"compile_s": round(time.perf_counter() - t0, 3)}
    node_kw = node_load_kw(engine)
    overlays: dict[str, dict[str, Any]] = {}
    result: dict[str, Any] = {
        "study_id": study_id,
        "feeder": feeder.code,
        "input_revision": revision,
        "study_types": kinds,
        "status": "done",
        "levels": levels,
        "limits": limits,
        "service_version": __version__,
    }
    if req.rerun_of:
        result["rerun_of"] = req.rerun_of

    feeder_of = merged["feeder_of"] if merged else None
    record = tables.Recorder(
        feeder, limits, tables.layout(feeder, node_kw, feeder_of), set(merged["synthetic"]) if merged else None
    )

    def solve_levels(case: str) -> dict[float, Snapshot]:
        snaps = {}
        for lv in levels:
            snaps[lv] = engine.solve(lv)
            record.add(engine, snaps[lv], lv, case)
        return snaps

    base_snaps = solve_levels("base")
    figures = None
    if merged:  # per-feeder figures need the engine to hold the solve they describe
        snap0 = engine.solve(levels[0]) if len(levels) > 1 else base_snaps[levels[0]]
        figures = multifeeder.feeder_figures(engine, snap0, merged["feeder_of"])
    base_find: list[dict[str, Any]] = []
    for lv, s in base_snaps.items():
        base_find += check(s, feeder, limits, lv, node_kw)
    timings["base_s"] = max(0.0, round(time.perf_counter() - t0 - timings["compile_s"], 3))
    all_snaps = list(base_snaps.values())
    primary = "voltage"

    if req.scenario is not None:
        pre: dict[int, dict[str, Any]] = {}
        phase_edits = [(i, e) for i, e in enumerate(req.scenario.edits) if e.op == "set_phase"]
        if phase_edits:  # the network itself changes: compile it again for the scenario
            from gridwright_study.core.netedit import apply_phase_edits

            new_net, pre = apply_phase_edits(req.network, feeder, phase_edits)
            _, engine = _fresh(req.model_copy(update={"network": new_net}))
        comp, applied = _apply(engine, req, req.scenario, pre)
        if comp.f is not feeder:  # a rebuilt circuit keeps its own list of assumptions
            feeder.assumptions.extend(comp.f.assumptions)
        node_kw = node_load_kw(engine)
        scen_snaps = solve_levels("scenario")
        _report_added(applied, scen_snaps)
        if merged:
            snap0 = engine.solve(levels[0]) if len(levels) > 1 else scen_snaps[levels[0]]
            figures = multifeeder.feeder_figures(engine, snap0, merged["feeder_of"])
        all_snaps += list(scen_snaps.values())
        scen_find: list[dict[str, Any]] = []
        for lv, s in scen_snaps.items():
            scen_find += check(s, feeder, limits, lv, node_kw)
        new, cleared = diff(base_find, scen_find)
        conn = [
            marker(
                feeder,
                f"node:{d['node']}",
                "connection",
                next((a.summary for a in applied if d["element"] in a.elements), d["kind"]),
            )
            for d in comp.der_nodes
        ]
        new_marks = [
            marker(feeder, f["element_ids"][0], "violation_new", f["title"]) for f in new[:50] if f["element_ids"]
        ]
        clr_marks = [
            marker(feeder, f["element_ids"][0], "violation_cleared", f["title"])
            for f in cleared[:50]
            if f["element_ids"]
        ]
        marks = [m for m in conn + new_marks + clr_marks if m]
        by_level = {}
        for lv in levels:
            b, s = base_snaps[lv].metrics(), scen_snaps[lv].metrics()
            by_level[f"{lv:g}"] = {"base": b, "scenario": s, "delta": delta(b, s)}
            for name, ov in build_overlays(study_id, feeder, lv, scen_snaps[lv], base_snaps[lv], marks, limits).items():
                overlays[f"{name}@{lv:g}"] = ov
        first = f"{levels[0]:g}"
        result.update(
            scenario_name=req.scenario.name,
            resolved=[a.to_dict() for a in applied],
            base=by_level[first]["base"],
            scenario=by_level[first]["scenario"],
            delta=by_level[first]["delta"],
            summary=by_level[first]["scenario"],
            by_level=by_level,
            violations=scen_find,
            violations_new=new,
            violations_cleared=cleared,
            violations_by_rule={"base": count_by_rule(base_find), "scenario": count_by_rule(scen_find)},
            worst=worst(feeder, scen_snaps[levels[0]]),
        )
        result["summary"]["violations"] = len(scen_find)
        result["base"]["violations"] = len(base_find)
        primary = "delta_voltage"
        recs = []
        if any(f["rule_id"] == "STUDY-PF-002" for f in new):
            recs = pv_limit_search(req, req.scenario, levels, limits, _fresh, _apply)
        result["recommendations"] = recs
        final_snaps = scen_snaps
        warnings = [f"Edit {a.index} ({a.op}): {', '.join(a.ignored)} has no effect" for a in applied if a.ignored]
        unsupplied = {*scen_snaps[levels[0]].off_nodes, *scen_snaps[levels[0]].dead_nodes}
        warnings += [
            f"Edit {a.index} ({a.op}): {a.nodes[0]} has no supply with the switches as they are, so it changes nothing"
            for a in sorted(applied, key=lambda a: a.index)
            if a.op in ("add_load", "add_der", "add_capacitor") and a.nodes and a.nodes[0] in unsupplied
        ]
        if req.scenario.sweep is not None:
            t_sweep = time.perf_counter()
            base_net = req.network or {}

            def circuit(scenario: Scenario) -> Engine:
                pre_applied: dict[int, dict[str, Any]] = {}
                net = base_net
                if phase_edits:
                    from gridwright_study.core.netedit import apply_phase_edits

                    net, pre_applied = apply_phase_edits(base_net, feeder, phase_edits)
                _, eng = _fresh(req.model_copy(update={"network": net}))
                _apply(eng, req, scenario, pre_applied)
                return eng

            swept = sweep.run(req.scenario, circuit, feeder, levels, limits, base_find)
            result["details"] = {"sweep": swept}
            result["table"] = sweep.table(swept)
            timings["sweep_s"] = round(time.perf_counter() - t_sweep, 3)
    else:
        by_level = {f"{lv:g}": s.metrics() for lv, s in base_snaps.items()}
        for lv, s in base_snaps.items():
            for name, ov in build_overlays(study_id, feeder, lv, s, None, [], limits).items():
                overlays[f"{name}@{lv:g}"] = ov
        result.update(
            summary=dict(by_level[f"{levels[0]:g}"]),
            by_level=by_level,
            violations=base_find,
            violations_by_rule={"base": count_by_rule(base_find)},
            recommendations=[],
            worst=worst(feeder, base_snaps[levels[0]]),
        )
        result["summary"]["violations"] = len(base_find)
        final_snaps = base_snaps
        warnings = []

    if reference is not None:
        result["compared_with"] = _compare(result, reference)

    if "load_growth" in kinds:
        grown = load_growth.run(engine, feeder, req.options, limits, node_kw, study_id, base_snaps.get(1.0))
        result.setdefault("details", {})["load_growth"] = grown["details"]
        overlays.update(grown["overlays"])
        all_snaps += grown["snaps"]
        primary = "loading" if req.scenario is None else primary

    for kind in [k for k in kinds if k in PHASE2]:
        primary = _phase2(kind, req, result, overlays, all_snaps, base_snaps, levels, limits, study_id, timings, feeder)

    unmapped = 0
    if merged:
        result["by_feeder"] = multifeeder.split_result(result, merged["feeder_of"], figures, merged["ties"])
        result["feeders"] = merged["feeders"]
        result["merge"] = {k: merged[k] for k in ("bus", "links", "renamed", "shared", "ties", "synthetic")}
        syn = set(merged["synthetic"])  # the substation bus and LINK-* sections are not on the map
        for ov in overlays.values():
            keep = [v for v in ov["values"] if v.get("id") not in syn]
            unmapped += len(ov["values"]) - len(keep)
            ov["values"] = keep
    result["primary_overlay"] = primary
    result["overlay_levels"] = sorted({float(k.split("@")[1]) for k in overlays})
    by_name: dict[str, list[float]] = {}
    for k in overlays:
        name, lv = k.split("@")
        by_name.setdefault(name, []).append(float(lv))
    result["overlay_levels_by_name"] = {n: sorted(v) for n, v in sorted(by_name.items())}
    result["overlays"] = {n: f"/studies/{study_id}/overlays/{n}" for n in sorted({k.split("@")[0] for k in overlays})}
    result["legends"] = {n: LEGENDS[n] for n in result["overlays"]}
    seen: set[tuple[str, str]] = set()
    assumptions = []
    for a in feeder.assumptions:
        if (a.element, a.field) not in seen:
            seen.add((a.element, a.field))
            assumptions.append(a.to_dict())
    result["assumptions"] = assumptions
    lost_loads = sum(1 for ld in feeder.loads if feeder.load_node(ld) is None)
    result["diagnostics"] = {
        "unmapped": unmapped,
        "unreachable_sections": len(feeder.unreachable_sections),
        "loads_not_placed": lost_loads,
        "deenergised_nodes": len(final_snaps[levels[0]].off_nodes),
        "element_counts": engine.export.counts,
    }
    if warnings:
        result["diagnostics"]["warnings"] = warnings
    if record.docs:
        result["tables"] = {
            "kinds": [k for k in tables.KINDS if f"{k}@{levels[0]:g}" in record.docs],
            "levels": sorted({d["level"] for d in record.docs.values()}, reverse=True),
            "href": f"/studies/{study_id}/elements",
        }
    # Merged networks can contain synthetic and renamed ids unsuitable for a direct diagram link.
    if not merged and all(s.converged for s in all_snaps):
        result["capacity"] = {"base": capacity(feeder, base_snaps[levels[0]], limits)}
        if req.scenario is not None:
            result["capacity"]["scenario"] = capacity(feeder, final_snaps[levels[0]], limits)
    result["engine"] = {
        "name": "opendss",
        "version": engine_version(),
        "converged": all(s.converged for s in all_snaps),
        "iterations": max((s.iterations for s in all_snaps), default=0),
    }
    timings["total_s"] = round(time.perf_counter() - t0, 3)
    result["timings"] = timings
    return Outcome(result, overlays, {"feeder.dss": engine.export.script}, record.docs)
