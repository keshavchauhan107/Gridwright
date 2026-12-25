"""Scenario edits that change the network itself before it is compiled (today: ``set_phase``).

Moving a single-phase lateral to another phase changes the terminals of every element in it, so it is applied to a
copy of the network JSON and the circuit is compiled again. The stored network is never touched.
"""

from __future__ import annotations

import copy
from typing import Any

from gridwright_study.core.feeder import Feeder, phase_set
from gridwright_study.errors import InvalidRequest, UnknownId
from gridwright_study.model import Edit


def lateral(feeder: Feeder, section_id: str) -> tuple[list[str], tuple[str, ...]]:
    """Sections of the lateral that starts at ``section_id`` (itself first) and its phases."""
    sec = feeder.sections.get(section_id)
    if sec is None:
        raise UnknownId(f"Unknown section {section_id!r}", [section_id])
    if sec.upstream is None or sec.downstream is None:
        raise InvalidRequest(f"Section {section_id} is not connected to the feeder")
    phases = sec.phases
    up = feeder.node_phases.get(sec.upstream, ())
    if len(phases) >= len(up) or len(phases) >= 3:
        raise InvalidRequest(
            f"Section {section_id} is not the start of a single- or two-phase lateral "
            f"({''.join(phases)} from a {''.join(up)} node)"
        )
    nodes = feeder.downstream_nodes(sec.downstream)
    out = [section_id] + [
        s.id for s in feeder.sections.values() if s.id != section_id and s.upstream in nodes and s.downstream in nodes
    ]
    return out, phases


def _remap(code: str | None, mapping: dict[str, str]) -> str | None:
    if not code or code == "NONE":
        return code
    letters = sorted({mapping.get(p, p) for p in phase_set(code)})
    return "".join(letters) or code


def apply_phase_edits(
    network: dict[str, Any], feeder: Feeder, edits: list[tuple[int, Edit]]
) -> tuple[dict[str, Any], dict[int, dict[str, Any]]]:
    """Copy of the network with each ``set_phase`` applied; per edit index, what was changed."""
    net = copy.deepcopy(network)
    sections = {s["id"]: s for s in net.get("sections", [])}
    devices_by_section: dict[str, list[dict[str, Any]]] = {}
    for d in net.get("devices", []):
        devices_by_section.setdefault(d["section_id"], []).append(d)
    load_by_device = {}
    for ld in net.get("loads", []):
        load_by_device.setdefault(ld["device_id"], []).append(ld)
    done: dict[int, dict[str, Any]] = {}
    for index, e in edits:
        if not e.section or not e.phases:
            raise InvalidRequest("set_phase needs section and phases (the new phase, e.g. 'A')")
        sids, old = lateral(feeder, e.section.removeprefix("section:"))
        new = tuple(p for p in "ABC" if p in e.phases)
        if len(new) != len(old):
            raise InvalidRequest(f"Section {e.section} has {len(old)} phase(s); give {len(old)} new phase(s)")
        sec = feeder.sections[sids[0]]
        up = feeder.node_phases.get(sec.upstream or "", ())
        if any(p not in up for p in new):
            raise InvalidRequest(f"Phase {''.join(new)} is not available at the start of {e.section}")
        mapping = dict(zip(old, new, strict=True))
        loads_moved = 0
        for sid in sids:
            s = sections[sid]
            s["phase"] = _remap(s.get("phase"), mapping) if phase_set(s.get("phase")) else "".join(new)
            for d in devices_by_section.get(sid, []):
                if d.get("phase"):
                    d["phase"] = _remap(d["phase"], mapping)
                for ld in load_by_device.get(d["id"], []):
                    if ld.get("phase"):
                        ld["phase"] = _remap(ld["phase"], mapping)
                    loads_moved += 1
        done[index] = {"sections": sids, "from": "".join(old), "to": "".join(new), "loads": loads_moved}
    return net, done
