"""What the service can do, for agents and UIs (``GET /catalogue``, MCP ``catalogue``)."""

from __future__ import annotations

from typing import Any

from gridwright_study.core.overlay import LEGENDS
from gridwright_study.core.tables import COLUMNS
from gridwright_study.model import IMPLEMENTED, PLANNED, SWEEPABLE

OPS = {
    "scale_load": "Multiply loads by factor. target: feeder | zone | node | consumer_class | section_ids | device",
    "add_load": "New load: at, kva, pf?, phases?, profile?",
    "add_der": "New DER: kind pv|bess|generator, at, kw (bess: + discharge, - charge), kwh?, pf?, control.mode?, "
    "schedule? (bess: 24 kW values, followed in daily studies)",
    "add_capacitor": "New capacitor: at, kvar, switched? {on_pu, off_pu}",
    "set_switch": "Open or close a switching device: device, state",
    "replace_conductor": "Reconductor: target.section or target.section_ids, equipment_id (item in equipment)",
    "replace_transformer": "Uprate a transformer: device, equipment_id (item in equipment)",
    "disable_element": "Take a section or device out of service: section | device",
    "set_source": "Source: pu, mva_sc3, mva_sc1, r1+x1",
    "set_profile": "Loads follow a daily shape in daily studies: target, profile (a name or 24 values)",
    "set_control": "Regulator vreg, band; capacitor on_pu, off_pu, state: device, params",
    "set_phase": "Move a single-phase lateral to another phase: section, phases",
    "add_protection": "Protective device at the start of a section (reliability): section, protection?",
}

RULES = {
    "STUDY-PF-001": "Undervoltage",
    "STUDY-PF-002": "Overvoltage",
    "STUDY-PF-003": "Conductor overloaded",
    "STUDY-PF-004": "Transformer overloaded",
    "STUDY-PF-005": "Power flow did not converge",
    "STUDY-PF-006": "Voltage unbalance",
    "STUDY-DER-002": "Reverse power flow",
    "STUDY-REL-001": "Load not supplied",
}


def catalogue() -> dict[str, Any]:
    return {
        "studies": [{"study_type": k, "description": v, "implemented": True} for k, v in IMPLEMENTED.items()]
        + [{"study_type": k, "implemented": False, "roadmap_phase": p} for k, p in PLANNED.items()],
        "scenario_ops": OPS,
        "sweep_fields": list(SWEEPABLE),
        "tables": {
            k: {c: " ".join(x for x in (d, f"({u})" if u else "") if x) for c, (_, u, d) in v.items()}
            for k, v in COLUMNS.items()
        },
        "target_kinds": ["node", "section", "device", "section_ids", "place", "zone", "consumer_class", "feeder"],
        "overlays": {k: v["title"] for k, v in LEGENDS.items()},
        "rules": RULES,
    }
