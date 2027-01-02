"""Scenario composer: validate, resolve targets, order edits and turn them into OpenDSS commands.

Spec: ``docs/scenario-dsl.md``. The platform network is never changed; edits only touch the compiled circuit.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import opendssdirect as dss

from gridwright_study.config import load_defaults
from gridwright_study.core.engine import Site
from gridwright_study.core.export import ElementRef, Export, dss_name, terminals
from gridwright_study.core.feeder import SQRT3, SWITCHING
from gridwright_study.errors import InvalidRequest, NotSupported, PlaceUnresolved, UnknownId
from gridwright_study.model import Edit, Scenario, Target, ignored_fields

PHASE_ORDER = {  # topology, equipment, loads, DER and shunts, controls
    "set_switch": 0,
    "disable_element": 0,
    "replace_conductor": 1,
    "replace_transformer": 1,
    "set_source": 1,
    "scale_load": 2,
    "add_load": 2,
    "set_profile": 2,
    "set_phase": 0,
    "add_der": 3,
    "add_capacitor": 3,
    "set_control": 4,
    "add_protection": 4,
}
EARTH_R_M = 6_371_008.8


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lon1, lat1, lon2, lat2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_R_M * math.asin(math.sqrt(h))


@dataclass
class Applied:
    index: int
    op: str
    summary: str
    nodes: list[str] = field(default_factory=list)
    distance_m: float | None = None
    place: str | None = None
    elements: list[str] = field(default_factory=list)
    connection: dict[str, Any] | None = None  # the new line to a place away from the network
    note: str | None = None
    state_by_level: dict[str, str] | None = None  # a switched bank: on or off at each load level
    ignored: list[str] = field(default_factory=list)  # fields given that this operation does not use

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"index": self.index, "op": self.op, "summary": self.summary}
        if self.nodes:
            out["nodes"] = self.nodes[:50]
            out["node_count"] = len(self.nodes)
        if self.distance_m is not None:
            out["distance_m"] = round(self.distance_m, 1)
        if self.place:
            out["place"] = self.place
        if self.elements:
            out["elements"] = self.elements[:50]
        for key in ("connection", "note", "state_by_level", "ignored"):
            if value := getattr(self, key):
                out[key] = value
        return out


@dataclass
class Supply:
    """Where an added load, DER or capacitor is connected."""

    node: str
    distance_m: float | None
    phases: tuple[str, ...]
    bus: str  # the OpenDSS bus: the node's, or the end of a new line
    kv_ln: float
    commands: list[str] = field(default_factory=list)  # the new line, if any
    connection: dict[str, Any] | None = None

    @property
    def kv(self) -> float:
        return self.kv_ln if len(self.phases) == 1 else self.kv_ln * SQRT3

    def where(self, target: Target) -> dict[str, Any]:
        """The :class:`Applied` fields that say where it went."""
        return {
            "nodes": [self.node],
            "distance_m": self.distance_m,
            "place": target.place.label if target.place else None,
            "connection": self.connection,
        }

    def over(self) -> str:
        return f", over a new {self.connection['length_m'] / 1000:.2f} km line" if self.connection else ""


class Composer:
    """Turns a scenario into DSS commands against one export."""

    def __init__(
        self,
        export: Export,
        equipment: list[dict[str, Any]],
        engine: Any = None,
        pre_applied: dict[int, dict[str, Any]] | None = None,
    ) -> None:
        self.engine = engine
        self.pre_applied = pre_applied or {}
        self.ex = export
        self.f = export.feeder
        self.names = export.names
        self.equipment = {(e["type"], e["id"]): e for e in equipment}
        self.defaults = load_defaults()
        self.by_device: dict[str, list[str]] = {}
        self.by_section: dict[str, list[str]] = {}
        for full, ref in self.names.elements.items():
            if ref.device:
                self.by_device.setdefault(ref.device, []).append(full)
            if ref.section and ref.kind in ("conductor", "switch", "jumper", "transformer", "regulator"):
                self.by_section.setdefault(ref.section, []).append(full)
        self.der_nodes: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ targets
    def _device(self, ident: str) -> dict[str, Any]:
        dev = self.f.device(ident)
        if dev is None and ":" in ident:
            kind, _, bare = ident.partition(":")
            dev = self.f.device(bare, kind)
        if dev is None:
            raise UnknownId(f"Unknown device {ident!r}", [ident])
        return dev

    def _node(self, nid: str) -> str:
        nid = nid.removeprefix("node:")
        if nid not in self.f.node_phases:
            raise UnknownId(f"Unknown or unreachable node {nid!r}", [nid])
        return nid

    def _section(self, sid: str) -> str:
        sid = sid.removeprefix("section:")
        if sid not in self.f.sections:
            raise UnknownId(f"Unknown section {sid!r}", [sid])
        return sid

    def place_node(self, target: Target, size_kw: float) -> tuple[str, float]:
        place = target.place
        if not (place is not None):
            raise InvalidRequest("The edit is missing a required field")
        if place.lonlat is None:
            raise PlaceUnresolved(
                f"Locate {place.label or 'the place'} on the map first (the study service does not geocode)",
                {"label": place.label},
            )
        level = target.level
        if level == "auto":
            level = "mv" if size_kw >= 200 else "any"
        cfg = self.defaults["connection"]
        best, best_d = self._nearest(place.lonlat, level)
        mv = self.f.kvll / SQRT3
        if target.level == "auto" and best and best_d > cfg["direct_m"] and self.f.node_kv_ln.get(best, mv) <= 1.0:
            far, far_d = self._nearest(place.lonlat, "mv")  # a low-voltage line does not reach that far
            if far is not None:
                best, best_d = far, far_d
        label = place.label or f"{place.lonlat[1]:.5f}, {place.lonlat[0]:.5f}"
        if best is None:
            raise PlaceUnresolved(
                f"No energised {level.upper()} node with a map position on feeder {self.f.code}", {"label": place.label}
            )
        if best_d > cfg["max_km"] * 1000:
            raise PlaceUnresolved(
                f"{label} is {best_d / 1000:.1f} km from the nearest point of feeder {self.f.code} ({best}). That is "
                f"beyond the {cfg['max_km']:g} km a new line is modelled for: check the place, or use another feeder",
                {"label": place.label, "node": best, "distance_m": round(best_d, 1), "max_km": cfg["max_km"]},
            )
        return best, best_d

    def _nearest(self, lonlat: tuple[float, float], level: str) -> tuple[str | None, float]:
        """The nearest energised node with a map position at a voltage level (``mv`` | ``lv`` | ``any``)."""
        mv = self.f.kvll / SQRT3
        best, best_d = None, math.inf
        for nid, ll in self.f.node_lonlat.items():
            if nid not in self.f.energised:
                continue
            kv = self.f.node_kv_ln.get(nid, mv)
            if level == "mv" and abs(kv - mv) > 0.05 * mv:
                continue
            if level == "lv" and kv > 1.0:
                continue
            d = haversine_m(lonlat, ll)
            if d < best_d:
                best, best_d = nid, d
        return best, best_d

    def supply(self, i: int, e: Edit, size_kw: float) -> Supply:
        """The connection point of an edit's ``at``. A place beyond ``connection.direct_m`` from the network gets a
        new line to it: connecting it at the nearest node would leave its voltage drop and losses out."""
        target = e.at
        if target is None:
            raise InvalidRequest("The edit is missing a required field")
        nodes, dist = self.nodes_of(target, size_kw)
        if not nodes:
            raise InvalidRequest(f"Edit {i}: the target has no node to connect to")
        node = nodes[0]
        ph = self._phases(node, e.phases)
        kv_ln = self.f.node_kv_ln.get(node, self.f.kvll / SQRT3)
        bus = self.names.bus(node)
        if dist is None or target.place is None or dist <= self.defaults["connection"]["direct_m"]:
            return Supply(node, dist, ph, bus, kv_ln)
        builder = self.ex.builder
        start = len(builder.cmds)
        code, amps = builder.linecode({"type": "overhead_line", "id": f"scenario:{i}"}, len(ph))
        codes = builder.cmds[start:]  # empty when the circuit already has this line code
        line, site = self.names.unique(f"sc_line_{i}"), self.names.unique(f"sc_site_{i}")
        label = target.place.label or "the new connection point"
        self.f.assume(
            f"scenario:{i}",
            "connection_line_m",
            round(dist, 1),
            "connection",
            f"{label} is {dist:.0f} m from the nearest node {node}: a straight line with the default conductor was "
            "added (a real route is longer)",
        )
        if self.engine is not None:
            full = f"line.{line.lower()}"
            self.engine.sites[site.lower()] = Site(i, label, node, full, kv_ln, dist, amps)
        cmd = (
            f"New Line.{line} phases={len(ph)} bus1={bus}{terminals(ph)} bus2={site}{terminals(ph)} "
            f"linecode={code} length={dist:.6g} units=m"
        )
        info = {"from_node": node, "length_m": round(dist, 1), "conductor": "default", "rating_a": amps}
        return Supply(node, dist, ph, site, kv_ln, [*codes, cmd], info)

    def nodes_of(self, target: Target, size_kw: float = 0.0) -> tuple[list[str], float | None]:
        k = target.kind
        if k == "node":
            return [self._node(target.node or "")], None
        if k == "place":
            nid, d = self.place_node(target, size_kw)
            return [nid], d
        if k == "section":
            sec = self.f.sections[self._section(target.section or "")]
            return ([sec.downstream] if sec.downstream else []), None
        if k == "device":
            dev = self._device(target.device or "")
            sec = self.f.sections[dev["section_id"]]
            return ([sec.downstream] if sec.downstream else []), None
        if k == "zone":
            if not (target.zone is not None):
                raise InvalidRequest("The edit is missing a required field")
            start = target.zone.downstream_of
            if start.removeprefix("node:") in self.f.node_phases:
                root = start.removeprefix("node:")
            else:
                dev = self._device(start)
                root = self.f.sections[dev["section_id"]].downstream or ""
            return sorted(self.f.downstream_nodes(root)), None
        if k == "section_ids":
            out = []
            for sid in target.section_ids or []:
                d = self.f.sections[self._section(sid)].downstream
                if d:
                    out.append(d)
            return out, None
        return list(self.f.order), None

    def loads_of(self, target: Target) -> list[str]:
        """DSS load names (lower case) selected by a target."""
        loads = self.names.loads
        if target.kind == "feeder":
            return list(loads)
        if target.kind == "consumer_class":
            want = (target.consumer_class or "").lower()
            return [n for n, info in loads.items() if (info.get("consumer_class") or "").lower() == want]
        if target.kind == "device" and self.f.device((target.device or "").removeprefix("spot_load:"), "spot_load"):
            did = (target.device or "").removeprefix("spot_load:")
            hit = [n for n, info in loads.items() if info["device_id"] == did]
            if hit:
                return hit
        nodes, _ = self.nodes_of(target)
        wanted = set(nodes)
        return [n for n, info in loads.items() if info["node"] in wanted]

    # ------------------------------------------------------------------ composing
    def compose(self, scenario: Scenario) -> tuple[list[str], list[Applied]]:
        ordered = sorted(enumerate(scenario.edits), key=lambda t: (PHASE_ORDER.get(t[1].op, 9), t[0]))
        commands: list[str] = []
        applied: list[Applied] = []
        for index, edit in ordered:
            cmds, info = getattr(self, f"_op_{edit.op}")(index, edit)
            info.ignored = ignored_fields(edit)
            commands.extend(cmds)
            applied.append(info)
        return commands, applied

    def _phases(self, node: str, wanted: str | None) -> tuple[str, ...]:
        have = self.f.node_phases[node]
        if wanted:
            ph = tuple(p for p in wanted if p in have)
            if not ph:
                raise InvalidRequest(f"Node {node} has phases {''.join(have)}, not {wanted}")
            return ph
        return have

    def _register(self, full: str, kind: str, node: str) -> None:
        self.names.elements[full] = ElementRef(full, kind)
        self.der_nodes.append({"element": full, "kind": kind, "node": node})

    def _op_scale_load(self, i: int, e: Edit) -> tuple[list[str], Applied]:
        if not (e.target and e.factor):
            raise InvalidRequest("The edit is missing a required field")
        names = self.loads_of(e.target)
        if not names:
            raise InvalidRequest(f"Edit {i}: the target selects no loads")
        cmds = []
        for n in names:
            info = self.names.loads[n]
            cmds.append(f"Edit Load.{n} kW={info['kw'] * e.factor:.6g} kvar={info['kvar'] * e.factor:.6g}")
        kw = sum(self.names.loads[n]["kw"] for n in names)
        return cmds, Applied(
            i,
            e.op,
            f"{len(names)} loads ({kw:.0f} kW) scaled by {e.factor:g}",
            nodes=sorted({self.names.loads[n]["node"] for n in names}),
        )

    def _op_add_load(self, i: int, e: Edit) -> tuple[list[str], Applied]:
        if not (e.at and e.kva is not None):
            raise InvalidRequest("The edit is missing a required field")
        pf = e.pf
        if pf is None:
            pf = float(self.defaults["load"]["pf"])
            self.f.assume(f"scenario:{i}", "pf", pf, "load.pf", "no power factor was given for the new load")
        at = self.supply(i, e, e.kva * abs(pf))
        node, ph = at.node, at.phases
        kw, kvar = e.kva * abs(pf), e.kva * math.sqrt(max(0.0, 1 - pf * pf))
        name = self.names.unique(f"sc_ld_{i}")
        cmd = (
            f"New Load.{name} phases={len(ph)} bus1={at.bus}{terminals(ph, neutral=len(ph) < 3)} conn=wye "
            f"kV={at.kv:.6g} kW={kw:.6g} kvar={kvar:.6g} model=1 vminpu=0.7 vmaxpu=1.3"
        )
        self.names.loads[name.lower()] = {
            "customer_id": e.label or f"scenario-{i}",
            "device_id": f"scenario-{i}",
            "node": node,
            "consumer_class": e.consumer_class,
            "kw": kw,
            "kvar": kvar,
        }
        self._register(f"load.{name.lower()}", "load", node)
        what = f"{e.kva:g} kVA load at {node}{at.over()}"
        if e.profile is not None:  # e.g. EV chargers with an evening shape
            values, label = self._profile_values(e.profile)
            self.engine.load_profiles[name.lower()] = values
            what += f", following the {label}"
        return [*at.commands, cmd], Applied(i, e.op, what, elements=[f"load.{name.lower()}"], **at.where(e.at))

    def _op_add_der(self, i: int, e: Edit) -> tuple[list[str], Applied]:
        if not (e.at and e.kw is not None and e.kind):
            raise InvalidRequest("The edit is missing a required field")
        at = self.supply(i, e, abs(e.kw))
        node, ph, kv = at.node, at.phases, at.kv
        bus = f"{at.bus}{terminals(ph, neutral=len(ph) < 3)}"
        pf = e.pf
        mode = e.control.mode if e.control and e.kind == "pv" else "fixed_pf"
        if pf is None:
            pf = float(self.defaults["der"]["pf"])
            if mode != "volt_var":  # volt-var sets the reactive power itself
                self.f.assume(f"scenario:{i}", "pf", pf, "der.pf", f"no power factor was given for the new {e.kind}")
        cmds: list[str] = list(at.commands)
        note = None
        if e.kind == "pv":
            kva = e.kva
            if not kva:
                ratio = float(self.defaults["pv"]["kva_over_kw"])
                kva = abs(e.kw) * ratio
                self.f.assume(
                    f"scenario:{i}", "inverter_kva", round(kva, 1), "pv.kva_over_kw", "no inverter rating was given"
                )
            name = self.names.unique(f"pv_{i}")
            cmds.append(
                f"New PVSystem.{name} phases={len(ph)} bus1={bus} kV={kv:.6g} kVA={kva:.6g} "
                f"Pmpp={abs(e.kw):.6g} irradiance=1 pf={pf:g} %cutin=0.1 %cutout=0.1 conn=wye"
            )
            full = f"pvsystem.{name.lower()}"
            if mode != "fixed_pf":
                cname = self.names.unique(f"crv_{i}")
                if mode == "volt_var":  # IEEE 1547-2018 category B default
                    cmds.append(
                        f"New XYCurve.{cname} npts=6 Xarray=[0.5 0.92 0.98 1.02 1.08 1.5] "
                        f"Yarray=[0.44 0.44 0 0 -0.44 -0.44]"
                    )
                    cmds.append(
                        f"New InvControl.ic_{name} DERList=[PVSystem.{name}] mode=VOLTVAR vvc_curve1={cname} "
                        f"voltage_curvex_ref=rated RefReactivePower=VARMAX"
                    )
                else:
                    cmds.append(f"New XYCurve.{cname} npts=4 Xarray=[0.5 1.06 1.1 1.5] Yarray=[1 1 0 0]")
                    cmds.append(
                        f"New InvControl.ic_{name} DERList=[PVSystem.{name}] mode=VOLTWATT "
                        f"voltwatt_curve={cname} voltage_curvex_ref=rated"
                    )
        elif e.kind == "bess":
            kwh, note = self._battery_energy(i, e)
            name = self.names.unique(f"bess_{i}")
            if e.schedule is not None:
                self.engine.battery_schedules[name.lower()] = (abs(e.kw), e.kw, [float(v) for v in e.schedule])
            state = "DISCHARGING" if e.kw > 0 else "CHARGING"
            cmds.append(
                f"New Storage.{name} phases={len(ph)} bus1={bus} kV={kv:.6g} kWrated={abs(e.kw):.6g} "
                f"kVA={abs(e.kw) * 1.1:.6g} kWhrated={kwh:.6g} %stored=50 %reserve=10 State={state} "
                f"%Discharge=100 %Charge=100 pf={pf:g} conn=wye"
            )
            full = f"storage.{name.lower()}"
        else:
            name = self.names.unique(f"gen_{i}")
            cmds.append(
                f"New Generator.{name} phases={len(ph)} bus1={bus} kV={kv:.6g} kW={abs(e.kw):.6g} "
                f"pf={pf if pf else 1.0:g} model=1 conn=wye"
            )
            full = f"generator.{name.lower()}"
        self._register(full, "der", node)
        what = {"pv": "PV", "bess": "battery", "generator": "generator"}[e.kind]
        if e.kind == "bess" and e.schedule is not None:
            what = "battery on its own 24-hour schedule"
        return cmds, Applied(
            i,
            e.op,
            f"{abs(e.kw):g} kW {what} at {node}{at.over()}",
            elements=[full],
            note=note,
            **at.where(e.at),
        )

    def _battery_energy(self, i: int, e: Edit) -> tuple[float, str | None]:
        """(kWh, note) of a battery; a schedule must fit the rating and the energy between the charge limits."""
        kw = abs(e.kw or 0.0)
        if e.schedule is None:
            if e.kwh:
                return e.kwh, None
            self.f.assume(
                f"scenario:{i}", "kwh", kw * 2, "bess.container", "no energy was given: 2 hours at full power"
            )
            return kw * 2, None
        values = [float(v) for v in e.schedule]
        if len(values) != 24:
            raise InvalidRequest(f"A battery schedule needs 24 hourly values in kW, got {len(values)}")
        if kw <= 0 or max(abs(v) for v in values) > kw * 1.0001:
            raise InvalidRequest(
                f"The battery schedule reaches {max(abs(v) for v in values):g} kW, more than its {kw:g} kW rating"
            )
        c = self.defaults["bess"]["container"]
        share, eff = float(c["soc_max"]) - float(c["soc_min"]), float(c["eff_roundtrip"])
        stored, low, high = 0.0, 0.0, 0.0  # change of the stored energy since midnight (charging losses included)
        for v in values:
            stored += -v if v > 0 else -v * eff
            low, high = min(low, stored), max(high, stored)
        need = (high - low) / share
        kwh = e.kwh
        if not kwh:
            kwh = float(math.ceil(max(kw * 2, need)))
            self.f.assume(f"scenario:{i}", "kwh", kwh, "bess.container", "no energy was given: enough for the schedule")
        elif need > kwh * 1.0001:
            raise InvalidRequest(
                f"The battery schedule needs {need:.0f} kWh of storage ({share * 100:.0f} % of it usable), "
                f"but the battery has {kwh:g} kWh"
            )
        note = (
            "the schedule is followed hour by hour in daily studies (losses_energy, yearly_energy, "
            f"voltage_regulation); a single solve uses kw = {e.kw:g}"
        )
        if abs(stored) > 0.02 * kwh:
            note += f"; over the day the stored energy changes by {stored:+.0f} kWh, so the schedule cannot repeat"
        return kwh, note

    def _op_add_capacitor(self, i: int, e: Edit) -> tuple[list[str], Applied]:
        if not (e.at and e.kvar):
            raise InvalidRequest("The edit is missing a required field")
        at = self.supply(i, e, e.kvar)
        node, ph = at.node, at.phases
        name = self.names.unique(f"sc_cap_{i}")
        cmds = [
            *at.commands,
            f"New Capacitor.{name} phases={len(ph)} bus1={at.bus}{terminals(ph)} "
            f"kvar={e.kvar:g} kV={at.kv:.6g} conn=wye",
        ]
        self._register(f"capacitor.{name.lower()}", "capacitor", node)
        what, note = f"{e.kvar:g} kvar capacitor at {node}{at.over()}", None
        if e.switched is not None:
            on, off = self._switching(i, e.switched)
            cmds.append(
                f"New CapControl.{name} capacitor={name} element=Capacitor.{name} terminal=1 type=voltage "
                f"ptratio={at.kv_ln * 1000 / 120:.6g} ONsetting={on * 120:.6g} OFFsetting={off * 120:.6g} Delay=15"
            )
            if self.engine is not None:
                self.engine.switched_banks.add(name)
            what = f"switched {what}"
            note = f"in service until the voltage passes {off:g} pu, back in below {on:g} pu"
        return cmds, Applied(i, e.op, what, elements=[f"capacitor.{name.lower()}"], note=note, **at.where(e.at))

    def _switching(self, i: int, given: dict[str, float]) -> tuple[float, float]:
        """Voltages (pu) at which a switched bank comes in and drops out."""
        if unknown := sorted(set(given) - {"on_pu", "off_pu"}):
            raise InvalidRequest(f"switched takes on_pu and off_pu, not {', '.join(unknown)}")
        out = {}
        for key, value in self.defaults["capacitor"]["switched"].items():
            out[key] = float(given.get(key) or value)
            if not given.get(key):
                self.f.assume(
                    f"scenario:{i}", key, value, "capacitor.switched", f"no {key} given for the switched bank"
                )
        if out["on_pu"] >= out["off_pu"]:
            raise InvalidRequest(f"switched needs on_pu below off_pu (got {out['on_pu']:g} and {out['off_pu']:g})")
        return out["on_pu"], out["off_pu"]

    def _op_set_switch(self, i: int, e: Edit) -> tuple[list[str], Applied]:
        dev = self._device(e.device or "")
        if dev["type"] not in SWITCHING:
            raise InvalidRequest(f"{dev['id']} is a {dev['type']}, not a switching device")
        uid = f"{dev['type']}:{dev['id']}"
        elems = self.by_device.get(uid, [])
        if not elems:
            raise InvalidRequest(f"Switch {dev['id']} is on a part of the network that is not modelled")
        verb = "Open" if e.state == "open" else "Close"
        return [f"{verb} {el} term=1" for el in elems], Applied(i, e.op, f"{dev['id']} {e.state}", elements=elems)

    def _op_disable_element(self, i: int, e: Edit) -> tuple[list[str], Applied]:
        if e.section:
            sid = self._section(e.section)
            elems = self.by_section.get(sid, [])
            what = f"section {sid}"
        else:
            dev = self._device(e.device or "")
            elems = self.by_device.get(f"{dev['type']}:{dev['id']}", [])
            what = f"{dev['type']} {dev['id']}"
        if not elems:
            raise InvalidRequest(f"{what} has no modelled element")
        cmds = []
        for el in elems:
            if el.startswith("capacitor."):
                # an opened capacitor terminal does not stay open: restoring the control state before a solve (and
                # a fault study) recloses it; take the bank and its controller out of the circuit instead
                cname = el.split(".", 1)[1]
                cmds.append(f"Edit Capacitor.{cname} enabled=no")
                if f"capcontrol.{cname}" in {c.lower() for c in dss.CapControls.AllNames()}:
                    cmds.append(f"Edit CapControl.{cname} enabled=no")
            else:
                cmds.append(f"Open {el} term=1")
        return cmds, Applied(i, e.op, f"{what} out of service", elements=elems)

    def _item(self, etype: str, eid: str) -> dict[str, Any]:
        item = self.equipment.get((etype, eid))
        if item is None:
            raise UnknownId(f"Equipment {etype}:{eid} is not in the request's equipment list", [f"{etype}:{eid}"])
        return item

    def _op_replace_conductor(self, i: int, e: Edit) -> tuple[list[str], Applied]:
        if not (e.target and e.equipment_id):
            raise InvalidRequest("The edit is missing a required field")
        sids = (
            [self._section(e.target.section)]
            if e.target.section
            else [self._section(s) for s in e.target.section_ids or []]
        )
        if not sids:
            raise InvalidRequest("replace_conductor needs target.section or target.section_ids")
        cmds: list[str] = []
        changed: list[str] = []
        swapped: set[str] = set()
        builder = self.ex.builder
        start = len(builder.cmds)
        for sid in sids:
            sec = self.f.sections[sid]
            conds = [d for d in sec.devices if d["type"] in ("cable", "overhead_line")]
            if not conds:
                raise InvalidRequest(f"Section {sid} has no conductor")
            for d in conds:
                # an overhead line may be replaced by a cable and the other way round
                other = "overhead_line" if d["type"] == "cable" else "cable"
                etype = other if (d["type"], e.equipment_id) not in self.equipment else d["type"]
                if (etype, e.equipment_id) not in self.equipment:
                    self._item(d["type"], e.equipment_id)  # unknown in both: named as the section's own type
                if etype != d["type"]:
                    swapped.add(f"{d['type']} replaced by {etype}".replace("_", " "))
                self.f.equipment.setdefault((etype, e.equipment_id), self.equipment[(etype, e.equipment_id)])
                fake = dict(d, type=etype, equipment_id=e.equipment_id)
                lc, amps = builder.linecode(fake, len(sec.phases))
                for full in self.by_device.get(f"{d['type']}:{d['id']}", []):
                    cmds_line = f"Edit {full} linecode={lc}"
                    self.names.elements[full].rating = amps
                    changed.append(full)
                    cmds.append(cmds_line)
        new_codes = builder.cmds[start:]
        n = len(sids)
        return new_codes + cmds, Applied(
            i,
            e.op,
            f"{n} section{'' if n == 1 else 's'} reconductored with {e.equipment_id}",
            elements=changed,
            note=", ".join(sorted(swapped)) or None,
        )

    def _op_replace_transformer(self, i: int, e: Edit) -> tuple[list[str], Applied]:
        dev = self._device(e.device or "")
        if dev["type"] != "transformer":
            raise InvalidRequest(f"{dev['id']} is not a transformer")
        item = self._item("transformer", e.equipment_id or "")
        kva = float(item.get("rated_kva") or 0)
        if kva <= 0:
            raise InvalidRequest(f"Transformer equipment {e.equipment_id} has no kVA rating")
        p = item.get("params") or {}
        z = float(p.get("z1_pct") or 0)
        if not z:
            bands = self.defaults["transformer"]["x_pct"]
            band = min(bands, key=lambda k: abs(int(k) - kva))
            z = float(bands[band])
            self.f.assume(
                f"equipment:{e.equipment_id}",
                "z1_pct",
                z,
                f"transformer.x_pct.{band}",
                "the transformer equipment has no impedance",
            )
        xr = float(p.get("xr_ratio") or 5)
        x_pct, r_pct = z * xr / math.sqrt(1 + xr * xr), z / math.sqrt(1 + xr * xr)
        cmds = []
        for full in self.by_device.get(f"transformer:{dev['id']}", []):
            cmds.append(f"Edit {full} kVAs=[{kva:g} {kva:g}] XHL={x_pct:.6g} %R={r_pct / 2:.6g}")
            self.names.elements[full].rating = kva
        return cmds, Applied(i, e.op, f"{dev['id']} replaced by {e.equipment_id} ({kva:g} kVA)")

    def _op_set_source(self, i: int, e: Edit) -> tuple[list[str], Applied]:
        parts, said = [], []
        if e.pu is not None and self.engine.tap_changer:  # the set point of the bus, not the voltage behind it
            self.engine.source_pu = e.pu
            said.append(f"pu={e.pu:g} at the substation bus")
        elif e.pu is not None:
            parts.append(f"pu={e.pu:g}")
        if e.mva_sc3 is not None:
            parts.append(f"MVAsc3={e.mva_sc3:g}")
        if e.mva_sc1 is not None:
            parts.append(f"MVAsc1={e.mva_sc1:g}")
        if e.r1 is not None and e.x1 is not None:
            parts.append(f"R1={e.r1:g} X1={e.x1:g}")
        if not parts and not said:
            raise InvalidRequest("set_source needs pu, mva_sc3, mva_sc1 or r1 and x1")
        cmds = [f"Edit Vsource.source {' '.join(parts)}"] if parts else []
        return cmds, Applied(i, e.op, "source changed: " + " ".join(said + parts))

    def _profile_values(self, profile: str | list[float]) -> tuple[list[float], str]:
        """24 multipliers of a load's kW: given inline, by a name in the request's profiles, or a named default."""
        if isinstance(profile, list):
            values, label = [float(x) for x in profile], "given profile"
        elif profile in self.engine.named_profiles:
            values, label = [float(x) for x in self.engine.named_profiles[profile]], f"profile {profile!r}"
        elif profile in (self.defaults.get("profiles") or {}):
            values, label = [float(x) for x in self.defaults["profiles"][profile]], f"typical profile {profile!r}"
        else:
            known = sorted({*self.engine.named_profiles, *(self.defaults.get("profiles") or {})})
            raise InvalidRequest(f"Unknown profile {profile!r}; known: {', '.join(known)}")
        if len(values) != 24 or min(values) < 0:
            raise InvalidRequest(f"A load profile needs 24 values >= 0 (multipliers of kW), got {len(values)}")
        return values, label

    def _op_set_profile(self, i: int, e: Edit) -> tuple[list[str], Applied]:
        """Loads follow their own 24-hour shape in daily studies (losses, BESS, regulation); single solves keep
        scaling them with the load level."""
        if not (e.target and e.profile is not None):
            raise InvalidRequest("set_profile needs target and profile")
        names = self.loads_of(e.target)
        if not names:
            raise InvalidRequest(f"Edit {i}: the target selects no loads")
        values, label = self._profile_values(e.profile)
        for n in names:
            self.engine.load_profiles[n] = values
        kw = sum(self.names.loads[n]["kw"] for n in names if n in self.names.loads)
        peak_h = max(range(24), key=values.__getitem__)
        return [], Applied(
            i,
            e.op,
            f"{len(names)} loads ({kw:.0f} kW) follow the {label} (highest at {peak_h:02d}:00)",
            nodes=sorted({self.names.loads[n]["node"] for n in names if n in self.names.loads}),
        )

    def _op_set_phase(self, i: int, e: Edit) -> tuple[list[str], Applied]:
        info = self.pre_applied.get(i)
        if info is None:
            raise InvalidRequest("set_phase must be applied before the circuit is compiled")
        return [], Applied(
            i,
            e.op,
            f"{len(info['sections'])} sections moved from phase {info['from']} to {info['to']}",
            elements=[f"section:{s}" for s in info["sections"]],
        )

    def _op_add_protection(self, i: int, e: Edit) -> tuple[list[str], Applied]:
        """A protective device at the start of a section: no electrical change (it is a closed switch); the
        reliability study reads it from the scenario to split the protection zones."""
        self._section(e.section or "")
        kind = e.protection or "fuse"
        return [], Applied(
            i, e.op, f"{kind} added at the start of section {e.section}", elements=[f"section:{e.section}"]
        )

    def _op_set_control(self, i: int, e: Edit) -> tuple[list[str], Applied]:
        """Regulator vreg/band; capacitor control on/off thresholds (pu) or state (on/off)."""
        dev = self._device(e.device or "")
        p = e.params or {}
        uid = f"{dev['type']}:{dev['id']}"
        elems = self.by_device.get(uid, [])
        cmds: list[str] = []
        if dev["type"] == "regulator":
            parts = [f"{k}={float(p[k]):g}" for k in ("vreg", "band") if k in p]
            if not parts:
                raise InvalidRequest("set_control on a regulator needs vreg and/or band (volts on a 120 V base)")
            cmds = [f"Edit RegControl.{el.split('.', 1)[1]} {' '.join(parts)}" for el in elems]
            what = ", ".join(parts)
        elif dev["type"] == "shunt_capacitor":
            name = next(
                (
                    el.split(".", 1)[1]
                    for el in self.names.elements
                    if el.startswith("capacitor.") and self.names.elements[el].device == uid
                ),
                None,
            )
            if name is None:
                raise InvalidRequest(f"Capacitor {dev['id']} is not modelled")
            parts = []
            if "on_pu" in p:
                parts.append(f"ONsetting={float(p['on_pu']) * 120:.6g}")
            if "off_pu" in p:
                parts.append(f"OFFsetting={float(p['off_pu']) * 120:.6g}")
            if parts:
                cmds.append(f"Edit CapControl.{name} {' '.join(parts)}")
            if "state" in p:
                on = str(p["state"]).lower() in ("on", "closed", "1", "true")
                if self.engine is None:
                    raise InvalidRequest("Capacitor state can only be set on a live circuit")
                self.engine.set_capacitor_states(name, [1 if on else 0])
                parts.append("on" if on else "off")
            if not parts:
                raise InvalidRequest("set_control on a capacitor needs on_pu, off_pu or state")
            what = ", ".join(parts)
        else:
            raise NotSupported(
                f"set_control supports regulators and capacitors, not {dev['type']} (protection settings are read "
                "from the device attributes in the network)"
            )
        return cmds, Applied(i, e.op, f"{dev['id']}: {what}", elements=elems)


def scenario_label(scenario: Scenario) -> str:
    return scenario.name or ", ".join(e.op for e in scenario.edits)


__all__ = ["Applied", "Composer", "dss_name", "haversine_m", "scenario_label"]
