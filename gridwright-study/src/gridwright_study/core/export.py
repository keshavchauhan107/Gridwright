"""Feeder (platform network + equipment) -> OpenDSS commands, with a two-way name map.

Spec: ``docs/mapping/network-to-opendss.md``. Every value taken from ``defaults/assumptions.yaml`` because the
data lacked it is recorded on ``Feeder.assumptions``.

Each section becomes a chain of series elements in flow order (upstream node -> downstream node): switching
devices (short switch lines), conductors (lines), transformers and regulators. Junction buses join the links.
A section with no series element gets a jumper. Loads, capacitors and DER (PV, batteries, generators) are shunt
elements at nodes.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from gridwright_study.config import load_defaults
from gridwright_study.core.feeder import (
    CONDUCTORS,
    DER_TYPES,
    PHASE_NUM,
    SQRT3,
    SWITCHING,
    Feeder,
    SectionInfo,
    secondary_kv_ln,
    transformer_phase_count,
    transformer_secondary_kv,
)

_SAFE = re.compile(r"[^A-Za-z0-9_]")


def dss_name(raw: str) -> str:
    name = _SAFE.sub("_", raw)
    return name if name[:1].isalpha() else f"n_{name}"


def terminals(phases: tuple[str, ...] | list[str], neutral: bool = False) -> str:
    out = "".join(f".{PHASE_NUM[p]}" for p in phases)
    return out + (".0" if neutral else "")


@dataclass
class ElementRef:
    """What a DSS element stands for on the platform side."""

    dss: str  # "line.x" (lower case, as the engine reports it)
    kind: str  # conductor | switch | jumper | transformer | regulator | load | capacitor | der
    section: str | None = None
    device: str | None = None  # device uid "<type>:<id>"
    rating: float | None = None  # A for lines, kVA for transformers


@dataclass
class NameMap:
    buses: dict[str, str] = field(default_factory=dict)  # dss bus (lower) -> node id; junctions absent
    node_bus: dict[str, str] = field(default_factory=dict)  # node id -> dss bus
    bus_kv_ln: dict[str, float] = field(default_factory=dict)  # dss bus -> base kV LN
    elements: dict[str, ElementRef] = field(default_factory=dict)  # dss full name (lower) -> ref
    section_head: dict[str, str] = field(default_factory=dict)  # section id -> first series element (lower)
    loads: dict[str, dict[str, Any]] = field(default_factory=dict)  # dss load name (lower) -> info
    _used: set[str] = field(default_factory=set)

    def unique(self, base: str) -> str:
        name = dss_name(base)
        candidate, i = name, 2
        while candidate.lower() in self._used:
            candidate = f"{name}_{i}"
            i += 1
        self._used.add(candidate.lower())
        return candidate

    def bus(self, node_id: str) -> str:
        if node_id not in self.node_bus:
            name = self.unique(f"b_{node_id}")
            self.node_bus[node_id] = name
            self.buses[name.lower()] = node_id
        return self.node_bus[node_id]


@dataclass
class TapChanger:
    """On-load tap changer of a substation transformer whose impedance is part of the source: the source voltage
    follows the load so the bus stays at its set point (``Engine.solve``)."""

    bus: str  # the OpenDSS bus it holds
    kv_ln: float
    pu: float  # set point
    range_pct: float
    kva: float | None = None


@dataclass
class Export:
    feeder: Feeder
    commands: list[str]
    names: NameMap
    frequency_hz: float
    counts: dict[str, int]
    sunlit: dict[str, float] = field(default_factory=dict)  # PV system -> irradiance at the moment of the loads
    builder: Any = None  # the _Builder, so scenarios can add line codes the same way
    tap_changer: TapChanger | None = None

    @property
    def script(self) -> str:
        return "\n".join(self.commands) + "\n"


# ---------------------------------------------------------------------------------------------- parameters
def _num(value: Any) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _first(params: dict[str, Any], *keys: str) -> float | None:
    for k in keys:
        v = _num(params.get(k))
        if v is not None:
            return v
    return None


def _cross_section_default(eid: str) -> tuple[dict[str, float], str] | None:
    table = load_defaults()["conductor"]["by_cross_section_al_mm2"]
    m = re.search(r"(?:^|[_\s])(\d{2,3})(?:[_\s]|SQ)", eid.upper())
    if not m:
        return None
    size = int(m.group(1))
    best = min(table, key=lambda k: abs(int(k) - size))
    return table[best], f"conductor.by_cross_section_al_mm2.{best}"


class _Builder:
    def __init__(self, feeder: Feeder, frequency_hz: float) -> None:
        self.f = feeder
        self.freq = frequency_hz
        self.sunlit: dict[str, float] = {}  # PV system -> irradiance at the moment of the loads
        self.tap_changer: TapChanger | None = None
        self.names = NameMap()
        self.cmds: list[str] = []
        self.linecodes: dict[tuple[str, int, int], str] = {}
        self.counts: dict[str, int] = {}
        self.defaults = load_defaults()

    def add(self, cmd: str, kind: str | None = None) -> None:
        self.cmds.append(cmd)
        if kind:
            self.counts[kind] = self.counts.get(kind, 0) + 1

    # ------------------------------------------------------------------ source
    def source(self) -> None:
        f, src = self.f, self.f.raw.get("source") or {}
        bus = self.names.bus(f.head)
        self.names.bus_kv_ln[bus.lower()] = f.kvll / SQRT3
        pu = 1.0
        op = [v for v in (src.get("operating_kv_ln") or []) if _num(v)]
        if op:
            pu = round(sum(op) / len(op) / (f.kvll / SQRT3), 6)
        if tap := src.get("tap_changer"):
            rng = _num(tap.get("range_pct")) or float(self.defaults["transformer"]["tap_range_pct"])
            self.tap_changer = TapChanger(bus.lower(), f.kvll / SQRT3, pu, rng, _num(tap.get("kva")))
        z = src.get("impedance") or {}
        item = f.equipment.get(("source", src.get("equipment_id") or "")) or {}
        params = item.get("params") or {}
        head = f"New Circuit.{dss_name(f.code)} basekv={f.kvll:g} pu={pu:g} phases=3 bus1={bus}"
        if any(_num(z.get(k)) for k in ("r1", "x1")):
            r0 = _num(z.get("r0")) or 0.0
            x0 = _num(z.get("x0")) or 0.0
            if not (r0 or x0):
                r0, x0 = 3 * float(z.get("r1") or 0), 3 * float(z.get("x1") or 0)
                f.assume("source", "z0", [r0, x0], "conductor.zero_sequence_factor", "source has no zero sequence")
            head += f" R1={float(z.get('r1') or 0):g} X1={float(z.get('x1') or 0):g} R0={r0:g} X0={x0:g}"
        else:
            sc = _first(params, "short_circuit_mva")
            if sc:
                head += f" MVAsc3={sc:g} MVAsc1={sc:g}"
                f.assume("source", "mva_sc1", sc, "source.mva_sc1", "single-phase fault level taken equal to 3-phase")
            else:
                d = self.defaults["source"]
                head += f" MVAsc3={d['mva_sc3']:g} MVAsc1={d['mva_sc1']:g} X1R1={d['x_r']:g} X0R0={d['x_r']:g}"
                f.assume(
                    "source",
                    "fault_level",
                    {"mva_sc3": d["mva_sc3"], "mva_sc1": d["mva_sc1"]},
                    "source.mva_sc3",
                    "the source has no impedance or fault level",
                )
        self.add("Clear")
        self.add(f"Set defaultbasefrequency={self.freq:g}")
        self.add(head)

    # ------------------------------------------------------------------ linecodes
    def linecode(self, device: dict[str, Any], nphases: int) -> tuple[str, float | None]:
        eid = device.get("equipment_id") or "_default"
        parallel = int(_num((device.get("attributes") or {}).get("parallel_cables")) or 1) or 1
        key = (eid, nphases, parallel)
        if key in self.linecodes:
            return self.linecodes[key], self._lc_amps[key]
        item = self.f.item(device) or {}
        p = item.get("params") or {}
        r1 = _first(p, "r1_ohm_per_km", "aclinesegment_r_value_ohm_per_km", "r25_ohm_per_km")
        x1 = _first(p, "x1_ohm_per_km", "aclinesegment_x_value_ohm_per_km")
        r0 = _first(p, "r0_ohm_per_km", "aclinesegment_r0_value_ohm_per_km")
        x0 = _first(p, "x0_ohm_per_km", "aclinesegment_x0_value_ohm_per_km")
        amps = _num(item.get("rated_current_a"))
        if amps is None:
            ka = _first(p, "aclinesegment_ratedcurrent_value_ka")
            amps = ka * 1000 if ka else None
        b1 = _first(p, "b1_us_per_km") or 0.0
        b0 = _first(p, "b0_us_per_km") or b1
        if r1 is None or x1 is None or not (r1 or x1):
            guess = _cross_section_default(eid)
            vals, keyname = guess or (self.defaults["conductor"]["default"], "conductor.default")
            r1, x1 = float(vals["r1"]), float(vals["x1"])
            self.f.assume(
                f"equipment:{eid}", "r1_x1_ohm_per_km", [r1, x1], keyname, f"conductor {eid} has no impedance"
            )
            if amps is None or amps <= 0:
                amps = float(vals["rated_current_a"])
        if r0 is None or x0 is None or not (r0 or x0):
            k = float(self.defaults["conductor"]["zero_sequence_factor"])
            r0, x0 = k * r1, k * x1
            self.f.assume(
                f"equipment:{eid}",
                "r0_x0_ohm_per_km",
                [r0, x0],
                "conductor.zero_sequence_factor",
                f"conductor {eid} has no zero sequence impedance",
            )
        if amps is None or amps <= 0:
            amps = float(self.defaults["conductor"]["default"]["rated_current_a"])
            self.f.assume(
                f"equipment:{eid}",
                "rated_current_a",
                amps,
                "conductor.default.rated_current_a",
                f"conductor {eid} has no current rating",
            )
        name = self.names.unique(f"lc_{eid}_{nphases}p" + (f"_x{parallel}" if parallel > 1 else ""))
        w = 2 * math.pi * self.freq
        c1 = b1 / w * 1000 if b1 else 0.0  # uS/km -> nF/km
        c0 = b0 / w * 1000 if b0 else 0.0
        n = parallel
        self.add(
            f"New LineCode.{name} nphases={nphases} units=km r1={r1 / n:g} x1={x1 / n:g} r0={r0 / n:g} "
            f"x0={x0 / n:g} c1={c1 * n:g} c0={c0 * n:g} normamps={amps * n:g} emergamps={amps * n * 1.5:g}",
            "LineCode",
        )
        self.linecodes[key] = name
        self._lc_amps[key] = amps * n
        return name, amps * n

    _lc_amps: dict[tuple[str, int, int], float]

    # ------------------------------------------------------------------ transformer
    def transformer(
        self, d: dict[str, Any], sec: SectionInfo, bus_a: str, bus_b: str, phases: tuple[str, ...], kv_ln_hv: float
    ) -> tuple[tuple[str, ...], float]:
        f = self.f
        item = f.item(d) or {}
        p = item.get("params") or {}
        eid = d.get("equipment_id") or ""
        n_t = transformer_phase_count(f, d, len(phases))
        lv_phases = phases[:n_t]
        kv_ln_lv = secondary_kv_ln(transformer_secondary_kv(f, d), n_t)
        kva = _num(item.get("rated_kva")) or _first(p, "loading_limit_1_kva")
        if not kva:
            m = re.search(r"(\d+(?:\.\d+)?)\s*KVA", eid, re.IGNORECASE)
            kva = float(m.group(1)) if m else None
        if not kva:
            kva = 100.0
            f.assume(
                f"transformer:{d['id']}",
                "rated_kva",
                kva,
                "transformer.rated_kva",
                f"no kVA rating for transformer equipment {eid or '(none)'}",
            )
        z = _first(p, "z1_pct")
        xr = _first(p, "xr_ratio")
        r_pct = _first(p, "r1_pct")
        if z:
            if r_pct is not None and r_pct < z:
                x_pct = math.sqrt(max(z * z - r_pct * r_pct, 1e-6))
            else:
                xr = xr if xr and xr > 0 else 5.0
                x_pct = z * xr / math.sqrt(1 + xr * xr)
                r_pct = z / math.sqrt(1 + xr * xr)
        else:
            bands = self.defaults["transformer"]["x_pct"]
            band = min((int(k) for k in bands), key=lambda k: abs(k - kva))
            x_pct = float(bands[band])
            r_pct = float(self.defaults["transformer"]["load_loss_pct"])
            f.assume(
                f"transformer:{d['id']}",
                "impedance_pct",
                {"x": x_pct, "r": r_pct},
                f"transformer.x_pct.{band}",
                f"no impedance for transformer equipment {eid or '(none)'}",
            )
        nll = _first(p, "no_load_loss_kw")
        nll_pct = nll / kva * 100 if nll else float(self.defaults["transformer"]["no_load_loss_pct"])
        hv = str(p.get("hv_connection") or "D").upper()
        hv_conn = "delta" if n_t == 3 and hv.startswith("D") else "wye"
        kvs = (kv_ln_hv, kv_ln_lv) if n_t == 1 else (kv_ln_hv * SQRT3, kv_ln_lv * SQRT3)
        hv_term = terminals(phases[:n_t], neutral=(hv_conn == "wye" and n_t < 3))
        lv_term = terminals(lv_phases, neutral=n_t < 3)
        name = self.names.unique(f"tr_{d['id']}")
        self.add(
            f"New Transformer.{name} phases={n_t} windings=2 buses=[{bus_a}{hv_term} {bus_b}{lv_term}] "
            f"conns=[{hv_conn} wye] kVs=[{kvs[0]:.6g} {kvs[1]:.6g}] kVAs=[{kva:g} {kva:g}] "
            f"XHL={x_pct:.6g} %R={r_pct / 2:.6g} %noloadloss={nll_pct:.6g}",
            "Transformer",
        )
        self.names.elements[f"transformer.{name.lower()}"] = ElementRef(
            f"transformer.{name.lower()}", "transformer", sec.id, f"transformer:{d['id']}", kva
        )
        return lv_phases, kv_ln_lv

    # ------------------------------------------------------------------ regulator
    def regulator(
        self, d: dict[str, Any], sec: SectionInfo, bus_a: str, bus_b: str, phases: tuple[str, ...], kv_ln: float
    ) -> None:
        item = self.f.item(d) or {}
        amps = _num(item.get("rated_current_a")) or 400.0
        kva = kv_ln * amps
        attrs = d.get("attributes") or {}
        vreg = float(attrs.get("vreg") or self.defaults["regulator"]["vreg"])
        band = float(attrs.get("band") or self.defaults["regulator"]["band"])
        if "vreg" not in attrs:
            self.f.assume(
                f"regulator:{d['id']}",
                "vreg_band",
                {"vreg": vreg, "band": band},
                "regulator.vreg",
                "regulator settings not in the data",
            )
        for ph in phases:
            name = self.names.unique(f"rg_{d['id']}_{ph}")
            t = f".{PHASE_NUM[ph]}"
            self.add(
                f"New Transformer.{name} phases=1 windings=2 buses=[{bus_a}{t} {bus_b}{t}] "
                f"kVs=[{kv_ln:.6g} {kv_ln:.6g}] kVAs=[{kva:g} {kva:g}] XHL=0.01 %R=0.0005 %noloadloss=0",
                "Transformer",
            )
            self.add(
                f"New RegControl.{name} transformer={name} winding=2 vreg={vreg:g} band={band:g} "
                f"ptratio={kv_ln * 1000 / 120:.6g}",
                "RegControl",
            )
            self.names.elements[f"transformer.{name.lower()}"] = ElementRef(
                f"transformer.{name.lower()}", "regulator", sec.id, f"regulator:{d['id']}", kva
            )

    # ------------------------------------------------------------------ sections
    def section(self, sec: SectionInfo) -> None:
        f = self.f
        up, down = sec.upstream, sec.downstream
        if up is None or down is None:
            return
        phases = sec.phases
        if not phases:
            return
        series = [d for d in sec.devices if d["type"] in CONDUCTORS | SWITCHING | {"transformer", "regulator"}]
        if sec.reversed:
            series = list(reversed(series))
        kv_ln = f.node_kv_ln.get(up, f.kvll / SQRT3)
        bus = self.names.bus(up)
        self.names.bus_kv_ln[bus.lower()] = kv_ln
        if not series:
            name = self.names.unique(f"jp_{sec.id}")
            end = self.names.bus(down)
            self.add(
                f"New Line.{name} phases={len(phases)} bus1={bus}{terminals(phases)} bus2={end}{terminals(phases)} "
                f"switch=yes",
                "Line",
            )
            self.names.elements[f"line.{name.lower()}"] = ElementRef(f"line.{name.lower()}", "jumper", sec.id)
            self.names.section_head.setdefault(sec.id, f"line.{name.lower()}")
            self.names.bus_kv_ln[end.lower()] = f.node_kv_ln.get(down, kv_ln)
            return
        for i, d in enumerate(series):
            last = i == len(series) - 1
            nxt = self.names.bus(down) if last else self.names.unique(f"j_{sec.id}_{i + 1}")
            n = len(phases)
            if d["type"] in CONDUCTORS:
                lc, amps = self.linecode(d, n)
                length = _num(d.get("length_m"))
                if not length or length <= 0:
                    length = 1.0
                    f.assume(
                        d["type"] + ":" + d["id"], "length_m", length, "conductor.length_m", "conductor has no length"
                    )
                name = self.names.unique(f"ln_{d['id']}")
                self.add(
                    f"New Line.{name} phases={n} bus1={bus}{terminals(phases)} bus2={nxt}{terminals(phases)} "
                    f"linecode={lc} length={length:.6g} units=m",
                    "Line",
                )
                self.names.elements[f"line.{name.lower()}"] = ElementRef(
                    f"line.{name.lower()}", "conductor", sec.id, f"{d['type']}:{d['id']}", amps
                )
                first = f"line.{name.lower()}"
            elif d["type"] in SWITCHING:
                item = f.item(d) or {}
                amps = _num(item.get("rated_current_a"))
                name = self.names.unique(f"sw_{d['id']}")
                extra = f" normamps={amps:g}" if amps and amps > 0 else ""
                self.add(
                    f"New Line.{name} phases={n} bus1={bus}{terminals(phases)} bus2={nxt}{terminals(phases)} "
                    f"switch=yes{extra}",
                    "Line",
                )
                if d.get("state") == "open":
                    self.add(f"Open Line.{name} term=1")
                self.names.elements[f"line.{name.lower()}"] = ElementRef(
                    f"line.{name.lower()}", "switch", sec.id, f"{d['type']}:{d['id']}", amps
                )
                first = f"line.{name.lower()}"
            elif d["type"] == "transformer":
                phases, kv_ln = self.transformer(d, sec, bus, nxt, phases, kv_ln)
                first = next(
                    k for k, v in reversed(self.names.elements.items()) if v.device == f"transformer:{d['id']}"
                )
            else:
                self.regulator(d, sec, bus, nxt, phases, kv_ln)
                first = next(k for k, v in self.names.elements.items() if v.device == f"regulator:{d['id']}")
            self.names.section_head.setdefault(sec.id, first)
            self.names.bus_kv_ln[nxt.lower()] = kv_ln
            bus = nxt

    # ------------------------------------------------------------------ shunts
    def loads(self) -> None:
        f = self.f
        dflt_pf = float(self.defaults["load"]["pf"])
        for load in f.loads:
            node = f.load_node(load)
            if node is None or node not in f.node_phases:
                continue
            node_ph = f.node_phases[node]
            phases = tuple(p for p in (load.get("phase") or "") if p in node_ph) or node_ph
            kv_ln = f.node_kv_ln.get(node, f.kvll / SQRT3)
            kv = kv_ln if len(phases) == 1 else kv_ln * SQRT3
            kva = _num(load.get("kva")) or 0.0
            pf = (_num(load.get("power_factor_pct")) or 0.0) / 100
            if not 0 < pf <= 1:
                pf = dflt_pf
                f.assume(f"load:{load.get('customer_id')}", "power_factor", pf, "load.pf", "load has no power factor")
            kw, kvar = kva * pf, kva * math.sqrt(max(0.0, 1 - pf * pf))
            name = self.names.unique(f"ld_{load.get('customer_id') or load['device_id']}")
            bus = self.names.bus(node)
            self.add(
                f"New Load.{name} phases={len(phases)} bus1={bus}{terminals(phases, neutral=len(phases) < 3)} "
                f"conn=wye kV={kv:.6g} kW={kw:.6g} kvar={kvar:.6g} model=1 vminpu=0.7 vmaxpu=1.3",
                "Load",
            )
            self.names.loads[name.lower()] = {
                "customer_id": load.get("customer_id"),
                "device_id": load["device_id"],
                "node": node,
                "consumer_class": load.get("consumer_class"),
                "kw": kw,
                "kvar": kvar,
            }
            self.names.elements[f"load.{name.lower()}"] = ElementRef(
                f"load.{name.lower()}",
                "load",
                f.section_of(load["device_id"], "spot_load"),
                f"spot_load:{load['device_id']}",
            )

    def capacitors(self) -> None:
        f = self.f
        for d in f.devices.values():
            if d["type"] != "shunt_capacitor":
                continue
            sec = f.sections.get(d["section_id"])
            if not sec or sec.upstream is None:
                continue
            loc = d.get("location", "to")
            node = sec.from_node if loc == "from" else sec.to_node if loc == "to" else sec.downstream
            if node not in f.node_phases:
                continue
            item = f.item(d) or {}
            p = item.get("params") or {}
            kvar = _first(p, "kvar") or _first(d.get("attributes") or {}, "kvar")
            if not kvar:
                m = re.search(r"(\d+(?:\.\d+)?)\s*KVAR", d.get("equipment_id") or "", re.IGNORECASE)
                kvar = float(m.group(1)) if m else 300.0
                if not m:
                    f.assume(
                        f"shunt_capacitor:{d['id']}",
                        "kvar",
                        kvar,
                        "capacitor.bank_sizes_kvar",
                        "capacitor size not in the data",
                    )
            phases = f.node_phases[node]
            kv_ln = f.node_kv_ln.get(node, f.kvll / SQRT3)
            kv = kv_ln if len(phases) == 1 else kv_ln * SQRT3
            conn = "delta" if str(p.get("connection", "")).upper().startswith("D") and len(phases) == 3 else "wye"
            name = self.names.unique(f"cp_{d['id']}")
            bus = self.names.bus(node)
            self.add(
                f"New Capacitor.{name} phases={len(phases)} bus1={bus}{terminals(phases)} conn={conn} "
                f"kvar={kvar:g} kV={kv:.6g}",
                "Capacitor",
            )
            if d.get("state") == "open":  # switched off in the network
                self.add(f"Edit Capacitor.{name} enabled=no")
            self.names.elements[f"capacitor.{name.lower()}"] = ElementRef(
                f"capacitor.{name.lower()}", "capacitor", sec.id, f"shunt_capacitor:{d['id']}"
            )
            attrs = d.get("attributes") or {}
            head = self.names.section_head.get(sec.id)
            if attrs.get("control_mode") == "switched" and attrs.get("v_on_pu") and head:
                pt = kv_ln * 1000 / 120
                elem = head.split(".", 1)
                self.add(
                    f"New CapControl.{name} capacitor={name} element={elem[0]}.{elem[1]} terminal=1 type=voltage "
                    f"ptratio={pt:.6g} ONsetting={float(attrs['v_on_pu']) * 120:.6g} "
                    f"OFFsetting={float(attrs.get('v_off_pu') or 1.05) * 120:.6g} Delay=15",
                    "CapControl",
                )

    # ------------------------------------------------------------------ distributed energy resources
    def ders(self) -> None:
        """PV, battery and generator devices, written exactly as a what-if ``add_der`` edit writes them
        (``core/scenario.py`` ``_op_add_der``), so a stored DER and the same DER added by a what-if solve the same.
        Ratings are device attributes (the platform's ``gridwright.domain.der`` convention)."""
        f = self.f
        for d in f.devices.values():
            if d["type"] not in DER_TYPES:
                continue
            sec = f.sections.get(d["section_id"])
            if not sec or sec.upstream is None:
                continue
            loc = d.get("location", "body")
            node = sec.from_node if loc == "from" else sec.to_node if loc == "to" else sec.downstream
            if node not in f.node_phases:
                continue
            uid = f"{d['type']}:{d['id']}"
            attrs = d.get("attributes") or {}
            kw = _num(attrs.get("kw"))
            if not kw or kw <= 0:
                f.assume(uid, "kw", None, "der", "the DER has no kW rating; it is not modelled")
                continue
            have = f.node_phases[node]
            wanted = d.get("phase")
            phases = tuple(p for p in (wanted or "") if p in have) or have
            kv_ln = f.node_kv_ln.get(node, f.kvll / SQRT3)
            kv = kv_ln if len(phases) == 1 else kv_ln * SQRT3
            bus = f"{self.names.bus(node)}{terminals(phases, neutral=len(phases) < 3)}"
            pf = _num(attrs.get("pf"))
            pf = 1.0 if pf is None or pf == 0 else pf
            kva = _num(attrs.get("kva"))
            if d["type"] == "pv":
                kva = kva or kw * float(self.defaults["pv"]["kva_over_kw"])
                name = self.names.unique(f"pv_{d['id']}")
                sun = _num(attrs.get("snapshot_irradiance"))
                if sun is not None:
                    self.sunlit[name] = sun
                self.add(
                    f"New PVSystem.{name} phases={len(phases)} bus1={bus} kV={kv:.6g} kVA={kva:.6g} "
                    f"Pmpp={kw:.6g} irradiance={1 if sun is None else sun:g} pf={pf:g} %cutin=0.1 %cutout=0.1 conn=wye",
                    "PVSystem",
                )
                full = f"pvsystem.{name.lower()}"
                mode = attrs.get("control_mode") or "fixed_pf"
                if mode in ("volt_var", "volt_watt"):
                    cname = self.names.unique(f"crv_{d['id']}")
                    if mode == "volt_var":  # IEEE 1547-2018 category B default
                        self.add(
                            f"New XYCurve.{cname} npts=6 Xarray=[0.5 0.92 0.98 1.02 1.08 1.5] "
                            f"Yarray=[0.44 0.44 0 0 -0.44 -0.44]"
                        )
                        self.add(
                            f"New InvControl.ic_{name} DERList=[PVSystem.{name}] mode=VOLTVAR vvc_curve1={cname} "
                            f"voltage_curvex_ref=rated RefReactivePower=VARMAX",
                            "InvControl",
                        )
                    else:
                        self.add(f"New XYCurve.{cname} npts=4 Xarray=[0.5 1.06 1.1 1.5] Yarray=[1 1 0 0]")
                        self.add(
                            f"New InvControl.ic_{name} DERList=[PVSystem.{name}] mode=VOLTWATT "
                            f"voltwatt_curve={cname} voltage_curvex_ref=rated",
                            "InvControl",
                        )
            elif d["type"] == "bess":
                kwh = _num(attrs.get("kwh"))
                if not kwh or kwh <= 0:
                    kwh = kw * 2
                    f.assume(uid, "kwh", kwh, "bess", "the battery has no kWh rating; 2 hours at its kW rating used")
                mode = attrs.get("dispatch_mode") or "idle"
                state = {"discharge": "DISCHARGING", "charge": "CHARGING"}.get(mode, "IDLING")
                if mode == "schedule":
                    f.assume(uid, "dispatch", "idle", "bess", "a snapshot solve does not follow the battery schedule")
                reserve = _num(attrs.get("soc_min_pct"))
                stored = _num(attrs.get("soc_initial_pct"))
                eff = _num(attrs.get("efficiency_pct"))
                extra = ""
                if eff and 0 < eff <= 100:  # round trip -> each way
                    one_way = math.sqrt(eff / 100) * 100
                    extra = f" %EffCharge={one_way:.6g} %EffDischarge={one_way:.6g}"
                name = self.names.unique(f"bess_{d['id']}")
                self.add(
                    f"New Storage.{name} phases={len(phases)} bus1={bus} kV={kv:.6g} kWrated={kw:.6g} "
                    f"kVA={kva or kw * 1.1:.6g} kWhrated={kwh:.6g} %stored={50 if stored is None else stored:g} "
                    f"%reserve={10 if reserve is None else reserve:g} State={state} "
                    f"%Discharge=100 %Charge=100 pf={pf:g} conn=wye{extra}",
                    "Storage",
                )
                full = f"storage.{name.lower()}"
            else:
                name = self.names.unique(f"gen_{d['id']}")
                self.add(
                    f"New Generator.{name} phases={len(phases)} bus1={bus} kV={kv:.6g} kW={kw:.6g} "
                    f"pf={pf:g} model=1 conn=wye" + (f" kVA={kva:.6g}" if kva else ""),
                    "Generator",
                )
                full = f"generator.{name.lower()}"
            self.names.elements[full] = ElementRef(full, "der", sec.id, uid, kva or None)

    def finish(self) -> None:
        bases = sorted({round(v * SQRT3, 4) for v in self.names.bus_kv_ln.values()} | {round(self.f.kvll, 4)})
        self.add(f"Set voltagebases=[{' '.join(f'{b:g}' for b in bases)}]")
        self.add("CalcVoltageBases")
        for bus, kv_ln in self.names.bus_kv_ln.items():
            self.add(f"SetkVBase bus={bus} kVLN={kv_ln:.6g}")
        self.add("Set maxiterations=100 maxcontroliter=50 tolerance=0.000001")


def export_feeder(feeder: Feeder, frequency_hz: float | None = None) -> Export:
    """Build the DSS command list for a feeder; the commands compile with nothing else."""
    frequency_hz = frequency_hz or feeder.frequency_hz
    b = _Builder(feeder, frequency_hz)
    b._lc_amps = {}
    b.source()
    for nid in feeder.order:  # breadth-first, so every bus exists before it is used downstream
        for sid in _sections_from(feeder, nid):
            b.section(feeder.sections[sid])
    b.loads()
    b.capacitors()
    b.ders()
    b.finish()
    return Export(feeder, list(b.cmds), b.names, frequency_hz, b.counts, b.sunlit, b, b.tap_changer)


def _sections_from(feeder: Feeder, node: str) -> list[str]:
    if not hasattr(feeder, "_by_upstream"):
        index: dict[str, list[str]] = {}
        for s in feeder.sections.values():
            if s.upstream is not None:
                index.setdefault(s.upstream, []).append(s.id)
        feeder._by_upstream = index  # type: ignore[attr-defined]
    return feeder._by_upstream.get(node, [])  # type: ignore[attr-defined]
