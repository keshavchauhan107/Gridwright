"""Follow-up suggestions for an answer: what a planner would most likely ask next.

Built from the question, the tools the turn used and the feeder it was about. No model call: suggestions arrive
with the answer and cost nothing. The LLM path uses these; the rule planner gives its own and keeps them.
"""

from __future__ import annotations

import re
from typing import Any

MAX = 3

#: What naturally follows each tool. ``{f}`` = the feeder code ("this feeder" when none is known).
_AFTER_TOOL: dict[str, list[str]] = {
    "run_load_flow": [
        "Which lines are overloaded on {f}?",
        "Show the voltage drop at the far end of {f}",
        "Suggest fixes for any violations on {f}",
    ],
    "validate_feeder": [
        "Fix the problems automatically on {f}",
        "Run load flow on {f}",
        "Explain the most serious finding",
    ],
    "check_clearances": ["Validate {f}", "Run load flow on {f}", "Show {f} on the map"],
    "auto_fix": ["Validate {f} again", "Run load flow on {f}", "Undo the last change"],
    "create_feeder": ["Validate {f}", "Run load flow on {f}", "Show {f} on the map"],
    "edit_feeder": ["Validate {f}", "Run load flow on {f}", "Undo the last change"],
    "plan_route": [
        "Design the feeder along this route",
        "Show an alternative route",
        "What is the route length?",
    ],
    "feeder_summary": ["Run load flow on {f}", "Validate {f}", "Show {f} in the schematic view"],
    "list_feeders": [
        "Summarise the largest feeder",
        "Which feeders have validation errors?",
        "Create a new feeder",
    ],
    "hierarchy_search": [
        "Show the hierarchy overview",
        "Which feeders hang under this substation?",
        "Add a feeder under it",
    ],
    "hierarchy_overview": [
        "List the feeders of the first substation",
        "Create a new substation",
        "Which feeders are not validated?",
    ],
    "search_equipment": [
        "Recommend a transformer for 500 kVA of load",
        "Compare the top two options",
        "Which cable suits a 300 A feeder?",
    ],
    "recommend_equipment": ["Use it on {f}", "Show other options", "Why this rating?"],
    "search_knowledge": [
        "How does {f} compare with that standard?",
        "Validate {f}",
        "Show the voltage limits",
    ],
    "similar_feeders": ["Compare {f} with the closest match", "Run load flow on {f}", "Validate {f}"],
    "set_switch": ["Run load flow on {f}", "Validate {f}", "Undo the last change"],
    "import_sld_sketch": ["Validate the imported feeder", "Show it on the map", "Run load flow on it"],
    "export_nahb": ["Validate {f}", "Run load flow on {f}"],
}

#: Question topics when no tool tells us more.
_TOPICS: list[tuple[re.Pattern[str], list[str]]] = [
    (
        re.compile(r"load ?flow|power ?flow|loading|overload", re.I),
        ["Which lines are overloaded on {f}?", "Show the voltage profile of {f}"],
    ),
    (
        re.compile(r"voltage|drop|regulation", re.I),
        ["Run load flow on {f}", "Which buses are below 0.94 pu?"],
    ),
    (
        re.compile(r"valid|error|issue|problem|check", re.I),
        ["Fix the problems automatically on {f}", "Explain the most serious finding"],
    ),
    (
        re.compile(r"transformer|dt\b|kva", re.I),
        ["Is any transformer overloaded on {f}?", "Recommend a transformer rating"],
    ),
    (
        re.compile(r"cable|line|conductor|route", re.I),
        ["Which cable suits a 300 A feeder?", "Plan a cable route"],
    ),
    (
        re.compile(r"substation|hierarchy|zone|region|circle|division", re.I),
        ["Show the hierarchy overview", "Which feeders hang under it?"],
    ),
    (re.compile(r"feeder", re.I), ["Summarise {f}", "Validate {f}", "Run load flow on {f}"]),
]

_GENERAL = ["List the feeders", "Validate the active feeder", "Run load flow on the active feeder", "/help"]
# platform feeder codes: FDR-11KV-900001, RVSD-11KV-013272, CIM9004-17.28KV-001140
_FEEDER = re.compile(r"\b[A-Z][A-Z0-9]{1,9}-\d{1,3}(?:\.\d+)?KV-\d{3,7}\b", re.I)

#: study tools: their follow-ups come from the result (study_followups), these are only the fallback
_STUDY_TOOLS = {
    "run_study",
    "what_if",
    "study_status",
    "rerun_study",
    "get_study",
    "apply_study_recommendation",
    "compare_studies",
    "show_study_overlay",
    "study_table",
}
_AFTER_TOOL_STUDY = {
    "run_study": [
        "What happens if load increases by 20 %?",
        "Where should capacitors go on {f}?",
        "How much PV can {f} take?",
    ],
    "what_if": [
        "How much PV can {f} take?",
        "Where should capacitors go on {f}?",
        "Run N-1 contingency on {f}",
    ],
    "apply_study_recommendation": ["Validate {f}", "Undo the last change", "Run load flow on {f}"],
}
APPLIABLE = {
    "add_capacitor",
    "add_protection",
    "add_der",
    "set_phase",
    "set_switch",
    "set_source",
    "replace_transformer",
    "set_control",
    "replace_conductor",
}
_BRIEF_KEYS = (
    "violations",
    "min_voltage_pu",
    "max_line_loading_pct",
    "max_transformer_loading_pct",
    "substation_transformer_loading_pct",
    "reverse_flow_kw",
    "losses_kw",
    "banks",
    "devices_failing_duty",
    "devices_failing_reach",
    "miscoordinated",
    "locations_over_8",
    "with_unserved_load",
    "ties",
    "moves",
    "nodes_over_thd",
    "resonance_risks",
    "saidi_h",
    "saidi_after_h",
    "maifi",
    "containers",
    "peak_reduction_pct",
    "cvr_energy_saving_pct",
    "recommended_starter",
    "starter",
    "motor_kw",
    "motor_node",
    "meets_limits",
    "holds",
    "boundary",
    "duration_h",
    "hours_undervoltage",
    "hours_overload",
    "energy_losses_mwh",
    "max_hosting_kw",
    "min_hosting_kw",
    "max_vuf_pct",
    "head_current_unbalance_pct",
)


def study_brief(r: dict[str, Any]) -> dict[str, Any]:
    """What follow-ups (and the agent's working context) need of a study result, kept small."""
    s = r.get("summary") or {}
    recs = []
    for x in (r.get("recommendations") or [])[:3]:
        ops = sorted({e.get("op", "") for e in (x.get("scenario") or {}).get("edits") or []})
        recs.append(
            {
                "title": x.get("title", "")[:90],
                "appliable": bool(set(ops) & APPLIABLE),
                "payback": (x.get("economics") or {}).get("simple_payback_years"),
            }
        )
    resolved = r.get("resolved") or []
    place = next((a.get("place") for a in resolved if a.get("place")), None)
    return {
        "study_id": r.get("study_id"),
        "status": r.get("status"),
        "feeder": r.get("feeder"),
        "study_types": list(r.get("study_types") or []),
        "scenario_name": r.get("scenario_name"),
        "what_if": "delta" in r,
        "place": place,
        "feeders": r.get("feeders"),
        "summary": {k: s[k] for k in _BRIEF_KEYS if k in s and s[k] is not None},
        "recs": recs,
        "ops": sorted({a.get("op", "") for a in resolved}),
    }


def study_followups(b: dict[str, Any], question: str = "") -> list[str]:
    """Next steps for a study result: apply what can be applied, then the study that naturally follows."""
    if not b or b.get("status") not in ("done", None):
        return [f"Check study {b.get('study_id')}"] if b and b.get("study_id") else []
    sid, kinds, s = b.get("study_id"), set(b.get("study_types") or []), b.get("summary") or {}
    scen, place = b.get("scenario_name") or "", b.get("place")
    out: list[str] = []
    for i, rec in enumerate(b.get("recs") or [], 1):
        if rec.get("appliable") and i <= 1:
            out.append(f"Apply recommendation {i} of study {sid}")
    if b.get("feeders"):  # several feeders of a substation
        out += [f"Check N-1 contingency for all feeders of {b.get('feeder')}", "Validate the active feeder"]
    if b.get("what_if"):
        has_pv = "PV" in scen or "solar" in scen.lower()
        if has_pv and s.get("reverse_flow_kw", 0) > 0 and place:
            out.append(f"Add a {max(100, round(s['reverse_flow_kw'] / 100) * 100)} kW battery at {place}")
        if scen.startswith("Load +") or "load" in question.lower():
            pct = scen.removeprefix("Load +").split(" ")[0] if scen.startswith("Load +") else "20"
            if "capacitor_placement" not in kinds:
                out.append(f"If load increases by {pct} %, where should capacitors go?")
            if "bess_siting" not in kinds:
                out.append(f"If load increases by {pct} %, where should batteries go to cut the peak?")
        if "kW" in scen and " at " in scen and "protection_adequacy" not in kinds:
            out.append(f"Add {scen} - are the breakers still adequate?")
        if "kW" in scen and " at " in scen and "harmonics" not in kinds:
            out.append(f"Add {scen} - what is the THD?")
        out.append("How much PV can this feeder take?")
    if "powerflow" in kinds and not b.get("what_if"):
        if s.get("violations"):
            out.append("Where should capacitors go to improve the voltage?")
        out += ["What happens if load increases by 20 %?", "How much PV can this feeder take?"]
    if "load_growth" in kinds:
        out += [
            "If load increases by 20 %, where should capacitors go?",
            "Where should batteries go to cut the peak?",
        ]
    if "capacitor_placement" in kinds:
        out += [
            "Is there harmonic resonance risk with the capacitors?",
            "What are the energy losses over the day?",
        ]
    if "protection_adequacy" in kinds:
        out += ["Are the fuses coordinated?", "What is the arc flash energy at the breaker?"]
    if "protection_coordination" in kinds:
        out += [
            "What is the arc flash energy at the breaker?",
            "Are the breakers adequately rated for the fault current?",
        ]
    if "arc_flash" in kinds:
        out += ["Are the fuses coordinated?", "Are the breakers adequately rated for the fault current?"]
    if "hosting_capacity" in kinds:
        out += [
            "Where should batteries go to cut the peak?",
            "Are the breakers adequately rated for the fault current?",
        ]
    if "bess_siting" in kinds:
        out += ["What are the annual energy losses?", "Where should capacitors go to reduce losses?"]
    if "losses_energy" in kinds:
        out += [
            "Where should capacitors go to reduce losses?",
            "Is the feeder unbalanced?",
            "What are the annual energy losses?",
        ]
    if "contingency_n1" in kinds:
        if not s.get("ties"):
            out.append("Where should we add fuses to improve reliability?")
        out.append("What are SAIFI and SAIDI here?")
    if "voltage_regulation" in kinds:
        out += ["What are the annual energy losses?", "Is the feeder unbalanced?"]
    if "unbalance" in kinds:
        out += ["What are the energy losses over the day?", "What is the THD on this feeder?"]
    if "harmonics" in kinds:
        if s.get("resonance_risks"):
            out.append("Where should capacitors go to improve the voltage?")
        out.append("Are there power quality issues if load increases by 20 %?")
    if "reliability" in kinds:
        out += [
            "What is MAIFI with fuse saving off?",
            "Run N-1 contingency on this feeder",
            "Are the fuses coordinated?",
        ]
    if "motor_starting" in kinds and s.get("motor_kw") and s.get("motor_node"):
        rec = s.get("recommended_starter")
        if rec and rec != s.get("starter"):
            out.append(
                f"Can we start a {s['motor_kw']:g} kW motor at node {s['motor_node']} with a "
                f"{rec.replace('_', '-')} starter?"
            )
        out.append("Are the breakers adequately rated for the fault current?")
    if "yearly_energy" in kinds:
        out += ["Where should batteries go to cut the peak?", "Where should capacitors go to reduce losses?"]
    if "microgrid_island" in kinds and s.get("boundary"):
        if s.get("duration_h", 24) < 24:
            out.append(f"Can the area below {s['boundary']} run as a microgrid for 24 hours?")
        out.append(
            f"Can the battery keep the area behind switch {s['boundary']} running overnight during an outage?"
        )
    asked = question.strip().lower().rstrip("?.! ")
    seen: list[str] = []
    for x in out:
        if x.lower().rstrip("?.! ") != asked and x not in seen:
            seen.append(x)
    return seen[: MAX + 1]


def _feeder(question: str, steps: list[dict[str, Any]], active: str | None) -> str | None:
    for text in [question, *(str(s.get("summary") or "") for s in reversed(steps))]:
        m = _FEEDER.search(text)
        if m:
            return m.group(0).upper()
    return active


def suggest(
    question: str,
    steps: list[dict[str, Any]],
    active_feeder: str | None = None,
    last_study: dict[str, Any] | None = None,
) -> list[str]:
    """Up to three follow-up questions for this answer, most relevant first, never repeating the question.
    ``last_study``: the brief of the thread's latest study; when this turn ran a study, its result drives the
    suggestions; otherwise an open recommendation of it is offered once more."""
    feeder = _feeder(question, steps, active_feeder)
    pool: list[str] = []
    tools = [str(s.get("tool")) for s in steps if s.get("status") != "error"]
    if last_study and any(t in _STUDY_TOOLS for t in tools):
        pool += study_followups(last_study, question)
    elif last_study and last_study.get("status") == "done":
        pool += [
            f"Apply recommendation {i} of study {last_study['study_id']}"
            for i, r in enumerate(last_study.get("recs") or [], 1)
            if r.get("appliable")
        ][:1]
    for tool in [t for t in tools if t in _AFTER_TOOL_STUDY][-1:]:
        pool += _AFTER_TOOL_STUDY[tool]
    for tool in reversed(tools):  # the last thing done drives the next step
        pool += _AFTER_TOOL.get(tool, [])
    # a specialist's task ("Run load flow analysis on …") says what was really done
    topic = " ".join([question, *(str(s.get("title") or "") for s in steps if s.get("tool") == "delegate")])
    for pattern, items in _TOPICS:
        if pattern.search(topic):
            pool += items
    pool += _GENERAL
    asked = question.strip().lower().rstrip("?.! ")
    out: list[str] = []
    for item in pool:
        text = item.replace("{f}", feeder or "this feeder")
        if feeder is None and "this feeder" in text and "active" not in text:
            text = text.replace("this feeder", "the active feeder")
        key = text.lower().rstrip("?.! ")
        if key == asked or key in (o.lower().rstrip("?.! ") for o in out):
            continue
        out.append(text)
        if len(out) == MAX:
            break
    return out
