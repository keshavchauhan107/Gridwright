"""``protection_adequacy``: fault duty and reach of breakers, reclosers and fuses (docs/studies/protection-adequacy.md).

Method (deterministic, from one OpenDSS fault study):

* ``Solve mode=faultstudy`` gives each bus's short-circuit sequence impedances (Z1, Z0). From them:
  three-phase ``I3 = V/|Z1|``, line-to-line ``Ill = sqrt(3) V / |2 Z1|``, single-line-to-ground
  ``Ilg = 3 V / |2 Z1 + Z0 + 3 Rf|`` (a single-phase bus reports its loop impedance, so ``Ilg = V / |Z + Rf|``).
* **Duty (STUDY-SC-001):** the largest fault current at the device must stay below its interrupting rating by
  ``fault_margin_min_pct``.
* **Reach (STUDY-SC-002):** a device's zone runs downstream to the next protective device and, for reach, stays at
  the device's voltage level (it ends at the distribution transformers). The smallest fault there (line-to-line
  bolted for phase protection, ground fault through ``Rf`` for ground protection) must be at least
  ``reach_factor`` x the pickup.
* **Not cleared (STUDY-SC-003):** sections whose smallest fault the covering device does not see, or with no
  protective device upstream.
* **Coordination (STUDY-SC-004, ratings only):** a downstream device that needs at least as much current to operate as
  the device upstream of it. Time-current curves are not in the data, so curve coordination is not checked.

Pickups are rarely in the data; the defaults (relay 1.5 x peak load current, ground 30 % of phase, fuse melting at
2 x rating) are reported as assumptions.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import opendssdirect as dss

from gridwright_study.config import load_defaults
from gridwright_study.core.engine import Engine
from gridwright_study.core.feeder import Feeder
from gridwright_study.core.overlay import marker
from gridwright_study.core.violations import finding

PROTECTIVE = {"breaker", "recloser", "fuse"}
SQRT3 = math.sqrt(3.0)


@dataclass
class BusFault:
    kv_ln: float
    i3: float  # A, three-phase bolted (0 for single-phase buses)
    ill: float  # A, line-to-line bolted (0 for single-phase buses)
    ilg: float  # A, single-line-to-ground bolted
    ilg_rf: float  # A, single-line-to-ground through Rf

    @property
    def imax(self) -> float:
        return max(self.i3, self.ilg, self.ill)

    @property
    def iphase_min(self) -> float:
        return self.ill if self.ill > 0 else self.ilg

    def to_dict(self) -> dict[str, float]:
        return {
            "i3_a": round(self.i3),
            "ill_a": round(self.ill),
            "ilg_a": round(self.ilg),
            "ilg_rf_a": round(self.ilg_rf),
        }


@dataclass
class Device:
    uid: str
    dev: dict[str, Any]
    section: str
    node: str  # downstream node of its section (start of its zone)
    bus: str  # DSS bus the device sits on (upstream side)
    rating_ka: float
    rating_source: str
    phase_pickup_a: float
    ground_pickup_a: float
    parent: str | None = None
    zone: list[str] = field(default_factory=list)  # nodes
    zone_sections: list[str] = field(default_factory=list)


def bus_faults(rf_ohm: float) -> dict[str, BusFault]:
    """Short-circuit currents of every bus after ``Solve mode=faultstudy``."""
    out: dict[str, BusFault] = {}
    for name in dss.Circuit.AllBusNames():
        dss.Circuit.SetActiveBus(name)
        kv = dss.Bus.kVBase()
        if kv <= 0:
            continue
        v = kv * 1000
        z1v, z0v = dss.Bus.Zsc1(), dss.Bus.Zsc0()
        if len(z1v) < 2:
            continue
        z1, z0 = complex(z1v[0], z1v[1]), complex(z0v[0], z0v[1])
        if abs(z1) < 1e-9:
            continue
        if dss.Bus.NumNodes() >= 2:
            i3 = v / abs(z1) if dss.Bus.NumNodes() >= 3 else 0.0
            ill = SQRT3 * v / abs(2 * z1)
            ilg = 3 * v / abs(2 * z1 + z0)
            ilg_rf = 3 * v / abs(2 * z1 + z0 + 3 * rf_ohm)
        else:  # single-phase bus: Zsc1 = Zsc0 = the loop impedance
            i3, ill = 0.0, 0.0
            ilg = v / abs(z1)
            ilg_rf = v / abs(z1 + rf_ohm)
        out[name.lower()] = BusFault(kv, i3, ill, ilg, ilg_rf)
    return out


def _rating_ka(feeder: Feeder, dev: dict[str, Any], kv_ln: float) -> tuple[float, str]:
    """(interrupting rating in kA, where it came from: data | default | implausible)."""
    d = load_defaults()["protection"]
    item = feeder.item(dev) or {}
    p = item.get("params") or {}
    raw = p.get("interrupting_ka") or p.get("breaking_ka")
    uid = f"{dev['type']}:{dev['id']}"
    try:
        val = float(raw) if raw is not None else 0.0
    except (TypeError, ValueError):
        val = 0.0
    note = ""
    if val > 200:  # CYME exports amps in this field (29000 = 29 kA)
        note = f"interrupting_ka {val:g} read as amps"
        val = val / 1000
    key = {"breaker": "breaker_breaking_ka", "recloser": "recloser_breaking_ka"}.get(
        dev["type"], "fuse_interrupting_ka"
    )
    dflt = float(d[key])
    floor = float(d.get("plausible_min_ka", 2.0)) if kv_ln >= 1.0 else 0.0
    if 0 < val < floor:
        feeder.assume(
            uid,
            "interrupting_ka",
            dflt,
            f"protection.{key}",
            f"rating in the data ({raw}) is implausible for a {kv_ln * SQRT3:.1f} kV device; default used",
        )
        return dflt, "implausible"
    if val > 0:
        if note:
            feeder.assume(uid, "interrupting_ka", val, "protection.interrupting_ka_units", note)
        return val, "data"
    feeder.assume(
        uid,
        "interrupting_ka",
        dflt,
        f"protection.{key}",
        f"no interrupting rating for {dev['type']} {dev.get('equipment_id') or ''}".strip(),
    )
    return dflt, "default"


def _pickups(feeder: Feeder, dev: dict[str, Any], load_a: float) -> tuple[float, float]:
    d = load_defaults()["protection"]
    uid = f"{dev['type']}:{dev['id']}"
    attrs = dev.get("attributes") or {}
    item = feeder.item(dev) or {}
    if dev["type"] == "fuse":
        rated = float(item.get("rated_current_a") or 0)
        if rated <= 0:
            rated = float(d.get("fuse_rated_a", 100))
            feeder.assume(uid, "rated_current_a", rated, "protection.fuse_rated_a", "fuse without a rating")
        melt = rated * float(d.get("fuse_melt_factor", 2.0))
        feeder.assume(uid, "melt_current_a", melt, "protection.fuse_melt_factor", "minimum melting current from rating")
        return melt, melt
    phase = attrs.get("pickup_a") or attrs.get("phase_pickup_a")
    ground = attrs.get("ground_pickup_a")
    if phase:
        phase = float(phase)
    else:
        phase = max(float(d["relay_pickup_factor"]) * load_a, float(d.get("relay_pickup_min_a", 50)))
        feeder.assume(
            uid,
            "phase_pickup_a",
            round(phase),
            "protection.relay_pickup_factor",
            f"no relay settings: {d['relay_pickup_factor']} x peak load current {load_a:.0f} A",
        )
    if ground:
        ground = float(ground)
    else:
        ground = max(float(d.get("ground_pickup_factor", 0.3)) * phase, float(d.get("ground_pickup_min_a", 20)))
        feeder.assume(
            uid, "ground_pickup_a", round(ground), "protection.ground_pickup_factor", "no ground relay settings"
        )
    return phase, ground


def run(
    feeder: Feeder,
    engine: Engine,
    options: dict[str, Any],
    limits: dict[str, float],
    study_id: str,
    peak_device_current: dict[str, float],
) -> dict[str, Any]:
    d = load_defaults()["protection"]
    rfs = [float(x) for x in options.get("fault_resistance_ohm") or [0, d.get("fault_resistance_ohm", 20)]]
    rf = max(rfs)
    margin_min = float(options.get("margin_min_pct") or limits.get("fault_margin_min_pct", 20))
    reach_factor = float(options.get("reach_factor") or d.get("reach_factor", 1.5))
    engine.command("Solve mode=faultstudy")
    faults = bus_faults(rf)
    names = engine.names
    code = feeder.code

    def node_fault(node: str) -> BusFault | None:
        bus = names.node_bus.get(node)
        return faults.get(bus.lower()) if bus else None

    # protective devices and the bus they sit on (bus1 of their switch line)
    devices: dict[str, Device] = {}
    for full, ref in names.elements.items():
        if ref.kind != "switch" or not ref.device or ref.device.split(":", 1)[0] not in PROTECTIVE:
            continue
        dev = feeder.devices[ref.device]  # by uid: a fuse and a cable may share an id
        sec = feeder.sections[dev["section_id"]]
        if not sec.energised or not sec.downstream or dev.get("state") == "open":
            continue
        dss.Circuit.SetActiveElement(full)
        bus = dss.CktElement.BusNames()[0].split(".", 1)[0].lower()
        load_a = peak_device_current.get(ref.device, 0.0)
        phase, ground = _pickups(feeder, dev, load_a)
        devices[ref.device] = Device(
            ref.device,
            dev,
            sec.id,
            sec.downstream,
            bus,
            *_rating_ka(feeder, dev, feeder.node_kv_ln.get(sec.upstream or "", 1.0)),
            phase,
            ground,
        )

    # zones: walk down from each device's node until the next protective device
    children: dict[str, list[tuple[str, str]]] = {}
    for s in feeder.sections.values():
        if s.upstream and s.downstream and s.energised:
            children.setdefault(s.upstream, []).append((s.id, s.downstream))
    dev_by_section: dict[str, list[str]] = {}
    for uid, dv in devices.items():
        dev_by_section.setdefault(dv.section, []).append(uid)
    for dv in devices.values():
        stack, seen = [dv.node], {dv.node}
        dv.zone, dv.zone_sections = [dv.node], [dv.section]
        while stack:
            n = stack.pop()
            for sid, child in children.get(n, []):
                if sid in dev_by_section or child in seen:
                    continue  # the next device's zone starts there
                seen.add(child)
                dv.zone.append(child)
                dv.zone_sections.append(sid)
                stack.append(child)
    # parents: the device whose zone holds this device's upstream node
    zone_owner = {n: uid for uid, dv in devices.items() for n in dv.zone}
    for dv in devices.values():
        up = feeder.sections[dv.section].upstream
        dv.parent = zone_owner.get(up) if up else None

    findings: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    margins: dict[str, float] = {}
    not_cleared: set[str] = set()
    for dv in sorted(devices.values(), key=lambda x: x.uid):
        bf = faults.get(dv.bus)
        if bf is None:
            continue
        isc_max = bf.imax
        margin = (dv.rating_ka * 1000 - isc_max) / isc_max * 100 if isc_max > 0 else math.inf
        margins[dv.uid] = margin
        duty_ok = margin >= margin_min
        if not duty_ok:
            sev = "error" if margin < 0 else "warning"
            findings.append(
                finding(
                    "STUDY-SC-001",
                    sev,
                    "Device under-rated for fault duty",
                    f"{dv.uid} must interrupt up to {isc_max / 1000:.2f} kA; rated {dv.rating_ka:.2f} kA"
                    f"{'' if dv.rating_source == 'data' else ' (rating assumed: ' + dv.rating_source + ')'} "
                    f"(margin {margin:.0f}%, need {margin_min:g}%)",
                    code,
                    [dv.uid],
                    value=round(margin, 1),
                    limit=margin_min,
                    suggestion="Replace with a device of higher interrupting rating",
                )
            )

        # reach: weakest fault in the zone at the device's own voltage level (the zone of a medium-voltage device
        # ends at the distribution transformers; faults behind them are the low-voltage protection's job)
        def same_level(nf: BusFault, bf: BusFault = bf) -> bool:
            return abs(nf.kv_ln - bf.kv_ln) <= 0.05 * bf.kv_ln

        # a fuse only sees bolted faults (it cannot detect a high-resistance one); relays check phase faults bolted
        # and ground faults through Rf against their ground pickup
        is_fuse = dv.dev["type"] == "fuse"

        def ground_of(f: BusFault, is_fuse: bool = is_fuse) -> float:
            return f.ilg if is_fuse else f.ilg_rf

        worst_phase, worst_ground, where = bf.iphase_min, ground_of(bf), dv.node
        for n in dv.zone:
            nf = node_fault(n)
            if nf is None or not same_level(nf):
                continue
            if min(nf.iphase_min, ground_of(nf)) < min(worst_phase, worst_ground):
                where = n
            worst_phase, worst_ground = min(worst_phase, nf.iphase_min), min(worst_ground, ground_of(nf))
        need_p, need_g = reach_factor * dv.phase_pickup_a, reach_factor * dv.ground_pickup_a
        if is_fuse:
            need_p = need_g = dv.phase_pickup_a  # melting current already carries the margin
        reach_ok = worst_phase >= need_p and worst_ground >= need_g
        if not reach_ok and worst_phase < math.inf:
            kind = "phase" if worst_phase < need_p else "ground"
            seen_a = worst_phase if kind == "phase" else worst_ground
            findings.append(
                finding(
                    "STUDY-SC-002",
                    "error",
                    "Fault at the end of the zone not seen",
                    f"{dv.uid}: smallest {kind} fault in its zone ({where}) is {seen_a:.0f} A, "
                    f"needs {(need_p if kind == 'phase' else need_g):.0f} A"
                    + (f" (Rf {rf:g} ohm)" if kind == "ground" and not is_fuse else ""),
                    code,
                    [dv.uid, f"node:{where}"],
                    value=round(seen_a),
                    limit=round(need_p if kind == "phase" else need_g),
                    suggestion="Lower the pickup, or add a recloser or fuse part-way along the zone",
                )
            )
            for sid in dv.zone_sections:
                sec = feeder.sections[sid]
                nf = node_fault(sec.downstream or "")
                if nf is None or not same_level(nf):
                    continue
                if nf.iphase_min < need_p or ground_of(nf) < need_g:
                    not_cleared.add(sid)
        rows.append(
            {
                "cells": [
                    dv.uid,
                    round(isc_max / 1000, 2),
                    round(dv.rating_ka, 2),
                    round(margin) if margin < 1e6 else None,
                    round(dv.phase_pickup_a),
                    round(min(worst_phase, worst_ground)) if worst_phase < math.inf else None,
                    "ok" if duty_ok and reach_ok else ("duty" if not duty_ok else "reach"),
                ],
                "ref": dv.uid,
                "lonlat": (marker(feeder, dv.uid, "failing_device", "") or {}).get("geometry", {}).get("coordinates"),
                "_sort": (0 if not (duty_ok and reach_ok) else 1, margin),
            }
        )

    # sections with no protective device upstream at all
    covered = {sid for dv in devices.values() for sid in dv.zone_sections}
    for sid, sec in feeder.sections.items():
        if sec.energised and sid not in covered:
            not_cleared.add(sid)
    if not_cleared:
        findings.append(
            finding(
                "STUDY-SC-003",
                "error",
                "Faults that may not be cleared",
                f"{len(not_cleared)} sections: a fault there is below the pickup of the device that covers them, or no "
                "protective device is upstream",
                code,
                [f"section:{s}" for s in sorted(not_cleared)[:200]],
                value=len(not_cleared),
                suggestion="Add sectionalising protection or revise settings",
            )
        )

    # coordination by operating current
    for dv in devices.values():
        up = devices.get(dv.parent or "")
        if up and dv.phase_pickup_a >= up.phase_pickup_a:
            findings.append(
                finding(
                    "STUDY-SC-004",
                    "warning",
                    "Protection may not coordinate",
                    f"{dv.uid} needs {dv.phase_pickup_a:.0f} A to operate, "
                    f"upstream {up.uid} needs {up.phase_pickup_a:.0f} A",
                    code,
                    [dv.uid, up.uid],
                    value=round(dv.phase_pickup_a),
                    limit=round(up.phase_pickup_a),
                    suggestion="The downstream device must operate on less current than the upstream one",
                )
            )

    node_ka = {}
    for n in feeder.node_phases:
        nf = node_fault(n)
        if nf is not None and n in feeder.energised:
            node_ka[n] = nf.imax / 1000
    mv_ln = feeder.kvll / SQRT3
    mv_ka = [v for n, v in node_ka.items() if abs(feeder.node_kv_ln.get(n, 0) - mv_ln) <= 0.05 * mv_ln]
    rows.sort(key=lambda r: r.pop("_sort"))
    duty_fail = sum(1 for f in findings if f["rule_id"] == "STUDY-SC-001")
    reach_fail = sum(1 for f in findings if f["rule_id"] == "STUDY-SC-002")
    head = node_fault(feeder.head)
    summary = {
        "devices": len(devices),
        "devices_failing_duty": duty_fail,
        "devices_failing_reach": reach_fail,
        "ratings_assumed": sum(1 for dv in devices.values() if dv.rating_source != "data"),
        "ratings_implausible": sum(1 for dv in devices.values() if dv.rating_source == "implausible"),
        "sections_not_cleared": len(not_cleared),
        "max_fault_ka": round(max(mv_ka), 3) if mv_ka else None,
        "head_fault_3ph_ka": round(head.i3 / 1000, 3) if head else None,
        "min_fault_a": round(
            min(
                (
                    faults[b].ilg_rf
                    for b in faults
                    if names.buses.get(b) in feeder.energised  # behind an open switch there is no source: 0 A
                    and abs(faults[b].kv_ln - feeder.kvll / SQRT3) <= 0.05 * feeder.kvll / SQRT3
                ),
                default=0,
            )
        ),
    }

    # overlays
    fail_marks = [
        marker(feeder, dv_uid, "failing_device", f"{dv_uid.split(':', 1)[1]}: margin {margins[dv_uid]:.0f}%")
        for dv_uid in margins
        if margins[dv_uid] < margin_min
    ]
    fail_marks += [
        marker(feeder, f["element_ids"][0], "failing_device", "zone end not seen")
        for f in findings
        if f["rule_id"] == "STUDY-SC-002"
    ]
    fail_marks = [m for m in fail_marks if m][:100]
    margin_vals = [
        {"id": u, "value": round(max(-100.0, min(m, 500.0)), 1), "label": f"{m:.0f}% margin"}
        for u, m in margins.items()
    ]
    margin_vals += [
        {"id": f"section:{s}", "value": -100.0, "label": "fault may not be cleared", "hatch": True}
        for s in sorted(not_cleared)
    ]
    fault_vals = [{"id": f"node:{n}", "value": round(v, 3), "label": f"{v:.2f} kA"} for n, v in node_ka.items()]
    fault_vals += [
        {"id": f"section:{sid}", "value": round(node_ka[s.downstream], 3), "label": f"{node_ka[s.downstream]:.2f} kA"}
        for sid, s in feeder.sections.items()
        if s.downstream in node_ka
    ]
    overlays = {
        "fault_margin": {"values": margin_vals, "markers": fail_marks},
        "fault_current": {"values": fault_vals, "markers": fail_marks},
    }
    return {
        "summary": summary,
        "violations": findings,
        "details": {
            "devices": [dict(zip(TABLE_COLUMNS, r["cells"], strict=False)) | {"ref": r["ref"]} for r in rows],
            "fault_levels": {n: node_fault(n).to_dict() for n in node_ka},  # type: ignore[union-attr]
            "not_cleared_sections": sorted(not_cleared),
            "fault_resistance_ohm": rf,
            "reach_factor": reach_factor,
            "margin_min_pct": margin_min,
        },
        "table": {"title": "Protective devices (worst first)", "columns": TABLE_COLUMNS, "rows": rows[:60]},
        "recommendations": [],
        "overlays": overlays,
        "primary": "fault_margin",
    }


TABLE_COLUMNS = [
    "Device",
    "Max fault (kA)",
    "Rating (kA)",
    "Margin (%)",
    "Pickup (A)",
    "Smallest zone fault (A)",
    "Problem",
]
