"""Gridwright Study recommendations -> the platform's edit commands, so a study result can change the stored feeder.

A recommendation is a list of scenario edits (gridwright-study/docs/scenario-dsl.md). The edits the platform's network
model can represent become edit commands (undoable, audited, re-validated by ``NetworkService.apply``); the rest are
reported as skipped with the reason. Nothing here talks to the study service.
"""

from __future__ import annotations

import math
from typing import Any

from gridwright.domain.der import ID_PREFIX, LABELS
from gridwright.domain.enums import DeviceType, EquipmentType
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.graph import NetworkGraph
from gridwright.domain.network import FeederNetwork

SWITCHING = {
    DeviceType.SWITCH,
    DeviceType.BREAKER,
    DeviceType.FUSE,
    DeviceType.RECLOSER,
    DeviceType.SECTIONALIZER,
}
CONDUCTORS = {DeviceType.CABLE, DeviceType.OVERHEAD_LINE}
NOT_REPRESENTABLE = {
    "scale_load": "load growth is a planning assumption, not a change to the network",
    "add_load": "a new customer load needs a supply point drawn in the network",
    "disable_element": "an outage is a study condition, not a change to the network",
    "set_profile": "load profiles are study inputs",
}


def _device(net: FeederNetwork, ident: str) -> Any:
    did = ident.split(":", 1)[1] if ":" in ident and not any(d.id == ident for d in net.devices) else ident
    return next((d for d in net.devices if d.id == did), None)


def _remap(code: str, mapping: dict[str, str]) -> str:
    letters = sorted({mapping.get(p, p) for p in code if p in "ABC"})
    return "".join(letters) or code


def _stub(net: FeederNetwork, node: str, tag: str, n: int, phases: str | None, graph: NetworkGraph,
          taken: set[str]) -> tuple[list[dict[str, Any]], str]:  # fmt: skip
    """add_node + add_section commands for a short section from ``node`` to a new node about 4 m away (so the
    shunt device at its ``to`` end can be seen on the map); returns the commands and the section id."""
    nodes = {n.id: n for n in net.nodes}
    sections = {s.id: s for s in net.sections}
    edge = graph.parent.get(node)
    phase = sections[edge.section_id].phase.value if edge else "ABC"
    if phases:
        phase = "".join(p for p in "ABC" if p in phases and p in phase) or phase
    nid, sid = f"{node}-{tag}{n}", f"{tag}-{node}-{n}"
    while nid in nodes or sid in sections or sid in taken or nid in taken:  # applied before
        n += 1
        nid, sid = f"{node}-{tag}{n}", f"{tag}-{node}-{n}"
    taken.update((nid, sid))
    ll = nodes[node].lonlat
    new_node: dict[str, Any] = {"id": nid}
    if ll:
        new_node["lonlat"] = [ll[0] + 0.00003, ll[1] + 0.00003]
    return [
        {"op": "add_node", "node": new_node},
        {"op": "add_section", "section": {"id": sid, "from_node": node, "to_node": nid, "phase": phase}},
    ], sid


def _der_attributes(e: dict[str, Any]) -> dict[str, Any]:
    """Device attributes (gridwright.domain.der) of an ``add_der`` edit: kW is the rating, its sign the dispatch."""
    kind, kw = e["kind"], float(e["kw"])
    attrs: dict[str, Any] = {"kw": abs(kw), "added_by": "gridwright-study"}
    if e.get("kva") is not None:
        attrs["kva"] = float(e["kva"])
    if e.get("pf") is not None:
        attrs["pf"] = float(e["pf"])
    if kind == "pv":
        attrs["control_mode"] = str((e.get("control") or {}).get("mode") or "fixed_pf")
    elif kind == "bess":
        attrs["kwh"] = float(e["kwh"]) if e.get("kwh") else abs(kw) * 2  # the what-if's default: 2 hours
        if isinstance(e.get("schedule"), list) and len(e["schedule"]) == 24:
            attrs.update(dispatch_mode="schedule", schedule=[float(v) for v in e["schedule"]])
        else:
            attrs["dispatch_mode"] = "discharge" if kw > 0 else "charge" if kw < 0 else "idle"
    return attrs


def commands_for(net: FeederNetwork, edits: list[dict[str, Any]],
                 library: EquipmentLibrary) -> tuple[list[dict[str, Any]], list[str], list[str]]:  # fmt: skip
    """(edit commands, what will be done, what is skipped and why)."""
    cmds: list[dict[str, Any]] = []
    done: list[str] = []
    skipped: list[str] = []
    graph: NetworkGraph | None = None
    nodes = {n.id: n for n in net.nodes}
    sections = {s.id: s for s in net.sections}
    added = 0
    taken = {d.id for d in net.devices}
    for e in edits:
        op = e.get("op")
        if op in NOT_REPRESENTABLE:
            skipped.append(f"{op}: {NOT_REPRESENTABLE[op]}")
            continue
        if op == "set_switch":
            d = _device(net, str(e.get("device", "")))
            if d is None or d.type not in SWITCHING:
                skipped.append(f"set_switch: no switching device {e.get('device')!r}")
                continue
            cmds.append({"op": "update_device", "type": d.type.value, "id": d.id, "state": e["state"]})
            done.append(f"{d.type.value} {d.id} {e['state']}")
        elif op == "replace_conductor":
            target = e.get("target") or {}
            sids = [target["section"]] if target.get("section") else list(target.get("section_ids") or [])
            for sid in sids:
                for d in net.devices:
                    if d.section_id == sid.removeprefix("section:") and d.type in CONDUCTORS:
                        etype = EquipmentType.for_device(d.type)
                        if etype is None or library.get(etype, e["equipment_id"]) is None:
                            skipped.append(
                                f"replace_conductor: {e['equipment_id']} is not a {d.type.value} in the library"
                            )
                            continue
                        cmds.append({"op": "update_device", "type": d.type.value, "id": d.id,
                                     "equipment_id": e["equipment_id"]})  # fmt: skip
                        done.append(f"{d.id} reconductored with {e['equipment_id']}")
        elif op == "replace_transformer":
            d = _device(net, str(e.get("device", "")))
            if d is None or d.type is not DeviceType.TRANSFORMER:
                skipped.append(f"replace_transformer: no transformer {e.get('device')!r}")
                continue
            cmds.append(
                {"op": "update_device", "type": "transformer", "id": d.id, "equipment_id": e["equipment_id"]}
            )
            done.append(f"transformer {d.id} replaced by {e['equipment_id']}")
        elif op == "add_capacitor":
            node = ((e.get("at") or {}).get("node") or "").removeprefix("node:")
            if node not in nodes:
                skipped.append("add_capacitor: the capacitor needs a node of the network (not a place)")
                continue
            graph = graph or NetworkGraph(net)
            edge = graph.parent.get(node)
            phase = sections[edge.section_id].phase.value if edge else "ABC"
            added += 1
            nid, sid, did = f"{node}-CAP{added}", f"CAP-{node}-{added}", f"CAP-{node}-{added}"
            ll = nodes[node].lonlat
            new_node: dict[str, Any] = {"id": nid}
            if ll:
                new_node["lonlat"] = [ll[0] + 0.00003, ll[1] + 0.00003]  # about 4 m away, so it can be seen
            kvar = float(e["kvar"])
            item = next((i for i in library.items if i.type.value == "shunt_capacitor"
                         and abs(float((i.params or {}).get("kvar") or 0) - kvar) < 1e-6), None)  # fmt: skip
            attrs: dict[str, Any] = {"kvar": kvar, "added_by": "gridwright-study"}
            if e.get("switched"):
                attrs.update(control_mode="switched", v_on_pu=e["switched"].get("on_pu", 0.98),
                             v_off_pu=e["switched"].get("off_pu", 1.03))  # fmt: skip
            cmds += [
                {"op": "add_node", "node": new_node},
                {"op": "add_section", "section": {"id": sid, "from_node": node, "to_node": nid, "phase": phase}},
                {"op": "add_device", "device": {"id": did, "type": "shunt_capacitor", "section_id": sid, "location": "to",
                                                "equipment_id": item.id if item else None, "attributes": attrs}},
            ]  # fmt: skip
            done.append(f"{kvar:g} kvar capacitor at {node}" + (" (switched)" if e.get("switched") else ""))
        elif op == "add_der":
            kind = str(e.get("kind") or "")
            node = ((e.get("at") or {}).get("node") or "").removeprefix("node:")
            if kind not in ("pv", "bess", "generator") or e.get("kw") is None:
                skipped.append("add_der: needs kind pv, bess or generator and kw")
                continue
            if node not in nodes:
                skipped.append(f"add_der: the {kind} needs a node of the network (not a place)")
                continue
            dtype = DeviceType(kind)
            graph = graph or NetworkGraph(net)
            added += 1
            stub, sid = _stub(net, node, ID_PREFIX[dtype], added, e.get("phases"), graph, taken)
            attrs = _der_attributes(e)
            device: dict[str, Any] = {"id": sid, "type": kind, "section_id": sid, "location": "to",
                                      "attributes": attrs}  # fmt: skip
            if e.get("label"):
                device["label"] = str(e["label"])
            cmds += [*stub, {"op": "add_device", "device": device}]
            what = f"{attrs['kw']:g} kW {LABELS[dtype]} at {node}"
            if kind == "bess":
                what += f" ({attrs['kwh']:g} kWh, {attrs['dispatch_mode']})"
            elif kind == "pv" and attrs["control_mode"] != "fixed_pf":
                what += f" ({attrs['control_mode'].replace('_', '-')})"
            done.append(what)
        elif op == "set_control":
            d = _device(net, str(e.get("device", "")))
            p = e.get("params") or {}
            if d is None or d.type not in (DeviceType.REGULATOR, DeviceType.SHUNT_CAPACITOR):
                skipped.append(f"set_control: only regulators and capacitors ({e.get('device')!r})")
                continue
            attrs = dict(d.attributes or {})
            if d.type is DeviceType.REGULATOR:
                attrs.update({k: float(p[k]) for k in ("vreg", "band") if k in p})
            else:
                if "on_pu" in p:
                    attrs["v_on_pu"] = float(p["on_pu"])
                if "off_pu" in p:
                    attrs["v_off_pu"] = float(p["off_pu"])
            cmd: dict[str, Any] = {
                "op": "update_device",
                "type": d.type.value,
                "id": d.id,
                "attributes": attrs,
            }
            if d.type is DeviceType.SHUNT_CAPACITOR and "state" in p:
                cmd["state"] = (
                    "closed" if str(p["state"]).lower() in ("on", "closed", "1", "true") else "open"
                )
            cmds.append(cmd)
            done.append(f"{d.type.value} {d.id}: " + ", ".join(f"{k} {v}" for k, v in p.items()))
        elif op == "set_source":
            if net.source is None:
                skipped.append("set_source: the feeder has no source")
                continue
            src = net.source.model_dump(mode="json")
            if e.get("pu") is not None:
                src["operating_kv_ln"] = [round(net.source.kvll / math.sqrt(3) * float(e["pu"]), 6)] * 3
            if e.get("r1") is not None and e.get("x1") is not None:
                imp = src.get("impedance") or {}
                imp.update(r1=float(e["r1"]), x1=float(e["x1"]))
                src["impedance"] = imp
            cmds.append({"op": "set_source", "source": src})
            done.append(
                "source set point " + (f"{float(e['pu']):.3f} pu" if e.get("pu") is not None else "changed")
            )
        elif op == "set_phase":
            sid = str(e.get("section", "")).removeprefix("section:")
            if sid not in sections:
                skipped.append(f"set_phase: no section {sid!r}")
                continue
            graph = graph or NetworkGraph(net)
            lateral = graph.downstream_sections(sid)
            old = [p for p in sections[sid].phase.value if p in "ABC"]
            new = [p for p in str(e.get("phases", "")) if p in "ABC"]
            if not lateral or len(old) != len(new):
                skipped.append(f"set_phase: {sid} is not a lateral that can move to {e.get('phases')}")
                continue
            mapping = dict(zip(old, new, strict=True))
            lat = set(lateral)
            for s in lateral:
                cmds.append(
                    {"op": "update_section", "id": s, "phase": _remap(sections[s].phase.value, mapping)}
                )
            for d in net.devices:
                if d.section_id in lat and d.phase is not None:
                    cmds.append({"op": "update_device", "type": d.type.value, "id": d.id,
                                 "phase": _remap(d.phase.value, mapping)})  # fmt: skip
            lat_devices = {d.id for d in net.devices if d.section_id in lat}
            for ld in net.loads:
                if ld.device_id in lat_devices and any(p in ld.phase.value for p in old):
                    moved = ld.model_dump(mode="json")
                    moved["phase"] = _remap(ld.phase.value, mapping)
                    cmds += [{"op": "remove_load", "device_id": ld.device_id, "customer_id": ld.customer_id},
                             {"op": "add_load", "load": moved}]  # fmt: skip
            done.append(
                f"lateral {sid} ({len(lateral)} sections) moved from phase {''.join(old)} to {''.join(new)}"
            )
        elif op == "add_protection":
            sid = str(e.get("section", "")).removeprefix("section:")
            kind = str(e.get("protection") or "fuse")
            if sid not in sections:
                skipped.append(f"add_protection: no section {sid!r}")
                continue
            dtype = DeviceType(kind)
            if any(d.section_id == sid and d.type is dtype for d in net.devices):
                skipped.append(f"add_protection: section {sid} already has a {kind}")
                continue
            etype = EquipmentType.for_device(dtype)
            item = next((i for i in library.items if i.type is etype), None) if etype else None
            cmds.append({"op": "add_device", "device": {
                "id": f"{kind.upper()}-{sid}", "type": kind, "section_id": sid, "location": "from", "state": "closed",
                "equipment_id": item.id if item else None, "attributes": {"added_by": "gridwright-study"}}})  # fmt: skip
            done.append(
                f"{kind} at the start of section {sid}"
                + (f" ({item.id})" if item else " (no rating in the library)")
            )
        else:
            skipped.append(f"{op}: not supported")
    return cmds, done, skipped
