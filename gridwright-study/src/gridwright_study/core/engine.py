"""Thin typed wrapper over OpenDSS (``opendssdirect``). One engine per process; never share across threads."""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Any

import opendssdirect as dss

from gridwright_study.config import load_defaults
from gridwright_study.core.export import Export
from gridwright_study.errors import EngineError

BATTERY_PREFIX = "gs_bess"


@dataclass
class Site:
    """A connection point away from the network: the end of a new line from ``node`` (``core/scenario.py``). It is not
    an element of the platform, so its results are kept apart from the nodes the map knows."""

    index: int  # the edit it belongs to
    label: str
    node: str
    line: str  # dss full name, lower case
    kv_ln: float
    length_m: float
    rating_a: float | None = None


@dataclass
class Snapshot:
    """Results of one solve, in platform terms."""

    converged: bool
    iterations: int
    node_vmin_pu: dict[str, float] = field(default_factory=dict)  # node id -> lowest phase pu
    node_vmax_pu: dict[str, float] = field(default_factory=dict)
    node_unbalance_pct: dict[str, float] = field(default_factory=dict)
    section_loading_pct: dict[str, float] = field(default_factory=dict)  # conductors only, worst element
    section_current_a: dict[str, float] = field(default_factory=dict)
    section_flow_kw: dict[str, float] = field(default_factory=dict)  # into the section at its upstream end
    transformer_loading_pct: dict[str, float] = field(default_factory=dict)  # device uid -> %
    device_current_a: dict[str, float] = field(default_factory=dict)  # switching device uid -> A
    losses_kw: float = 0.0
    losses_kvar: float = 0.0
    source_kw: float = 0.0
    source_kvar: float = 0.0
    substation_loading_pct: float | None = None  # the substation transformer inside the source, if its kVA is known
    load_kw: float = 0.0
    load_kvar: float = 0.0
    der_kw: float = 0.0
    dead_nodes: list[str] = field(default_factory=list)  # should be energised but have no voltage
    off_nodes: list[str] = field(default_factory=list)  # de-energised by an open switch, as designed
    open_switches: dict[str, str] = field(default_factory=dict)  # solved switch uid -> section id
    sites: dict[str, dict[str, Any]] = field(default_factory=dict)  # site bus -> voltage and loading of its new line
    banks_on: dict[str, bool] = field(default_factory=dict)  # switched banks added by the scenario: in service or not

    def highest_voltage(self) -> float:
        """Highest voltage anywhere, the ends of new connection lines included."""
        return max([*self.node_vmax_pu.values(), *(s["v_max_pu"] for s in self.sites.values())], default=0.0)

    def metrics(self) -> dict[str, Any]:
        live = {k: v for k, v in self.node_vmin_pu.items() if v > 0.05}
        out: dict[str, Any] = {
            "converged": self.converged,
            "iterations": self.iterations,
            "losses_kw": round(self.losses_kw, 3),
            "losses_kvar": round(self.losses_kvar, 3),
            "load_kw": round(self.load_kw, 3),
            "load_kvar": round(self.load_kvar, 3),
            "source_kw": round(self.source_kw, 3),
            "source_kvar": round(self.source_kvar, 3),
            "losses_pct": round(self.losses_kw / self.load_kw * 100, 3) if self.load_kw > 1e-9 else 0.0,
            "reverse_flow_kw": round(max(0.0, -self.source_kw), 3),
            "der_kw": round(self.der_kw, 3),
            "dead_nodes": len(self.dead_nodes),
            "deenergised_nodes": len(self.off_nodes),
        }
        for name, p, q in (("source_pf", self.source_kw, self.source_kvar), ("load_pf", self.load_kw, self.load_kvar)):
            if (pf := power_factor(p, q)) is not None:
                out[name] = pf
        if live:
            n = min(live, key=live.__getitem__)
            out.update(min_voltage_pu=round(live[n], 5), min_voltage_node=n)
            vmax = {k: self.node_vmax_pu[k] for k in live}
            n = max(vmax, key=vmax.__getitem__)
            out.update(max_voltage_pu=round(vmax[n], 5), max_voltage_node=n)
        if self.section_loading_pct:
            s = max(self.section_loading_pct, key=self.section_loading_pct.__getitem__)
            out.update(max_line_loading_pct=round(self.section_loading_pct[s], 2), max_line_loading_section=s)
        if self.transformer_loading_pct:
            t = max(self.transformer_loading_pct, key=self.transformer_loading_pct.__getitem__)
            out.update(
                max_transformer_loading_pct=round(self.transformer_loading_pct[t], 2), max_transformer_loading_device=t
            )
        if self.substation_loading_pct is not None:
            out["substation_transformer_loading_pct"] = round(self.substation_loading_pct, 2)
        if self.node_unbalance_pct:
            u = max(self.node_unbalance_pct, key=self.node_unbalance_pct.__getitem__)
            out.update(max_unbalance_pct=round(self.node_unbalance_pct[u], 3), max_unbalance_node=u)
        return out


def power_factor(kw: float, kvar: float) -> float | None:
    """|kW| / kVA; None without power."""
    kva = math.hypot(kw, kvar)
    return round(abs(kw) / kva, 4) if kva > 1e-3 else None


#: Below this load level a solve is a light-load check.
LIGHT_LOAD = 0.5
#: How close a tap changer brings the bus to its set point (pu).
TAP_BAND = 0.0005


class Engine:
    """Compile an export, apply edits, solve, read results."""

    def __init__(self, export: Export) -> None:
        self.export = export
        self.names = export.names
        # loads with their own 24-hour profile (set_profile, add_load with profile): name -> multipliers of the
        # load's kW; they follow it in daily runs (solve with ``hour``) and the load level otherwise
        self.load_profiles: dict[str, list[float]] = {}
        self._profile_base: dict[str, tuple[float, float]] = {}
        self.named_profiles: dict[str, list[float]] = {}
        # batteries with their own 24-hour schedule (add_der schedule): name -> (rated kW, kW in a single solve, kW
        # per hour), + = discharge; they follow it in daily runs and keep the single value otherwise
        self.battery_schedules: dict[str, tuple[float, float, list[float]]] = {}
        self._battery_now: dict[str, float] = {}
        self.sites: dict[str, Site] = {}  # bus (lower case) -> connection point at the end of a new line
        self.switched_banks: set[str] = set()  # capacitors with a CapControl added by a scenario
        # stored PV whose data gives the sun at the moment of the loads (``attributes.snapshot_irradiance``)
        self.sunlit: dict[str, float] = dict(export.sunlit)
        # substation transformer inside the source: the source voltage that holds the bus, by (load level, hour)
        self.tap_changer = replace(export.tap_changer) if export.tap_changer else None
        self._emf: dict[tuple[float, int | None], float] = {}

    def _apply_sun(self, load_mult: float, hour: int | None) -> None:
        """The sun that belongs to a load level: the hour's in a daily run, full sun for a light-load check (the
        worst case for voltage rise), else the one in the data (a feeder that peaks in the evening has none)."""
        daily = load_defaults()["pv"]["irradiance_daily"]
        for name, snapshot in self.sunlit.items():
            sun = daily[hour % 24] if hour is not None else 1.0 if load_mult < LIGHT_LOAD else snapshot
            dss.Text.Command(f"Edit PVSystem.{name} irradiance={sun:.6g}")

    def _apply_profiles(self, load_mult: float, hour: int | None) -> None:
        for name, values in self.load_profiles.items():
            if name not in self._profile_base:  # first solve after the edits: read the load as the scenario left it
                dss.Loads.Name(name)
                self._profile_base[name] = (dss.Loads.kW(), dss.Loads.kvar())
                dss.Text.Command(f"Edit Load.{name} status=fixed")
            kw, kvar = self._profile_base[name]
            m = values[hour % len(values)] if hour is not None else load_mult
            dss.Text.Command(f"Edit Load.{name} kW={kw * m:.6g} kvar={kvar * m:.6g}")

    def apply_batteries(self, hour: int | None) -> None:
        for name, (rated, single, values) in self.battery_schedules.items():
            kw = values[hour % len(values)] if hour is not None else single
            if self._battery_now.get(name) == kw:  # an Edit forces a slower solve
                continue
            self._battery_now[name] = kw
            share = abs(kw) / rated * 100 if rated else 0.0
            if share < 1e-6:
                state = "State=IDLING"
            elif kw > 0:
                state = f"State=DISCHARGING %Discharge={share:.6g}"
            else:
                state = f"State=CHARGING %Charge={share:.6g}"
            dss.Text.Command(f"Edit Storage.{name} {state}")

    def node_of(self, bus: str) -> str | None:
        """The platform node of a bus; a connection point away from the network counts as the node it hangs on."""
        site = self.sites.get(bus)
        return site.node if site else self.names.buses.get(bus)

    def run(self, commands: list[str]) -> None:
        for cmd in commands:
            dss.Text.Command(cmd)
            err = dss.Error.Description() if hasattr(dss, "Error") else ""
            if err:
                raise EngineError(f"OpenDSS rejected: {cmd[:160]}", err)

    def compile(self) -> None:
        dss.Basic.AllowForms(False)
        try:
            self.run(self.export.commands)
        except Exception as exc:  # opendssdirect raises DSSException on command errors
            if isinstance(exc, EngineError):
                raise
            raise EngineError(f"OpenDSS could not compile the feeder: {exc}") from exc
        self._capture_controls()

    def _capture_controls(self) -> None:
        """Regulator taps and capacitor states as compiled, so each solve starts from the same control state
        (otherwise a tap moved by one solve would carry into the next and results would depend on order)."""
        self._taps: dict[str, list[float]] = {}
        i = dss.Transformers.First()
        while i > 0:
            name = dss.Transformers.Name()
            taps = []
            for w in range(1, dss.Transformers.NumWindings() + 1):
                dss.Transformers.Wdg(w)
                taps.append(dss.Transformers.Tap())
            self._taps[name] = taps
            i = dss.Transformers.Next()
        self._caps: dict[str, list[int]] = {}
        i = dss.Capacitors.First()
        while i > 0:
            self._caps[dss.Capacitors.Name()] = list(dss.Capacitors.States())
            i = dss.Capacitors.Next()
        self._controlled = (bool(self._taps) and dss.RegControls.Count() > 0) or dss.CapControls.Count() > 0

    def adopt_controls(self) -> None:
        """Capacitors a scenario added start every solve from the state they were added in, like the compiled ones."""
        for name in dss.Capacitors.AllNames() if dss.Capacitors.Count() else []:
            if name not in self._caps:
                dss.Capacitors.Name(name)
                self._caps[name] = list(dss.Capacitors.States())
        self._controlled = self._controlled or dss.CapControls.Count() > 0

    def _restore_controls(self) -> None:
        if not getattr(self, "_controlled", False):
            return
        for name, taps in self._taps.items():
            dss.Transformers.Name(name)
            for w, tap in enumerate(taps, 1):
                dss.Transformers.Wdg(w)
                dss.Transformers.Tap(tap)
        for name, states in self._caps.items():
            dss.Capacitors.Name(name)
            dss.Capacitors.States(states)

    def command(self, cmd: str) -> None:
        try:
            dss.Text.Command(cmd)
        except Exception as exc:
            raise EngineError(f"OpenDSS rejected: {cmd[:160]}: {exc}") from exc

    def set_capacitor_states(self, name: str, states: list[int]) -> None:
        """Switch a capacitor and keep that as its starting state for later solves."""
        dss.Capacitors.Name(name)
        dss.Capacitors.States(states)
        if hasattr(self, "_caps"):
            self._caps[dss.Capacitors.Name()] = list(states)

    def solve(
        self, load_mult: float = 1.0, mode: str = "snapshot", keep_controls: bool = False, hour: int | None = None
    ) -> Snapshot:
        """``keep_controls``: start from the taps and capacitor states the last solve left (a day run in sequence);
        otherwise every solve starts from the compiled control state, so results never depend on solve order.
        ``hour`` (0-23): an hour of a daily run, so loads with their own profile take that hour's value."""
        if not keep_controls:
            self._restore_controls()
        if self.load_profiles:
            self._apply_profiles(load_mult, hour)
        if self.sunlit:
            self._apply_sun(load_mult, hour)
        if self.battery_schedules:
            self.apply_batteries(hour)
        level = (round(load_mult, 6), hour)
        if self.tap_changer:
            self._set_emf(self._emf.get(level, self.tap_changer.pu))
        self.command(f"Set mode={mode}")
        self.command(f"Set loadmult={load_mult:g}")
        self.command("Set controlmode=static")
        try:
            dss.Solution.Solve()
            if self.tap_changer:
                self._emf.setdefault(level, self.hold_bus())
        except Exception as exc:
            return (
                Snapshot(converged=False, iterations=0, dead_nodes=[])
                if "converge" in str(exc).lower()
                else self._raise(exc)
            )
        return self.read()

    # ------------------------------------------------------------------ source voltage
    @property
    def source_pu(self) -> float:
        """The voltage set point: of the bus a tap changer holds, else of the source itself."""
        if self.tap_changer:
            return self.tap_changer.pu
        dss.Vsources.Name("source")
        return dss.Vsources.PU()

    @source_pu.setter
    def source_pu(self, pu: float) -> None:
        if self.tap_changer:
            self.tap_changer.pu = pu
            self._emf.clear()
        self._set_emf(pu)

    def _set_emf(self, pu: float) -> None:
        self.command(f"Edit Vsource.source pu={pu:.7g}")

    def hold_bus(self) -> float:
        """After a solve: move the source voltage, as a tap changer would, until the bus is at its set point or the
        tap changer at the end of its range, and solve again. Returns the source voltage (pu). A direct
        ``dss.Solution.Solve`` (a motor start, a fault) leaves it alone: taps move in tens of seconds."""
        tap = self.tap_changer
        dss.Vsources.Name("source")
        emf = dss.Vsources.PU()
        if tap is None:
            return emf
        low, high = 1 - tap.range_pct / 100, 1 + tap.range_pct / 100
        for _ in range(6):
            dss.Circuit.SetActiveBus(tap.bus)
            volts = dss.Bus.SeqVoltages()
            bus_pu = volts[1] / 1000 / tap.kv_ln if len(volts) >= 3 else 0.0
            if bus_pu < 0.05 or abs(tap.pu - bus_pu) <= TAP_BAND:  # not supplied, or there
                break
            new = min(high, max(low, emf + tap.pu - bus_pu))
            if abs(new - emf) < 1e-6:
                break
            emf = new
            self._set_emf(emf)
            dss.Solution.Solve()
        return emf

    @staticmethod
    def _raise(exc: Exception) -> Snapshot:
        raise EngineError(f"OpenDSS solve failed: {exc}") from exc

    # ------------------------------------------------------------------ reading
    def read(self) -> Snapshot:
        names = self.names
        snap = Snapshot(converged=bool(dss.Solution.Converged()), iterations=int(dss.Solution.Iterations()))
        # voltages: AllNodeNames "bus.phase" aligned with AllBusMagPu
        per_bus: dict[str, list[float]] = {}
        for node_name, pu in zip(dss.Circuit.AllNodeNames(), dss.Circuit.AllBusMagPu(), strict=False):
            bus = node_name.split(".", 1)[0]
            if bus in names.buses:
                per_bus.setdefault(bus, []).append(pu)
        for bus, values in per_bus.items():
            nid = names.buses[bus]
            snap.node_vmin_pu[nid] = min(values)
            snap.node_vmax_pu[nid] = max(values)
            if len(values) == 3 and min(values) > 0.05:
                # IEC voltage unbalance factor: negative- over positive-sequence voltage
                dss.Circuit.SetActiveBus(bus)
                seq = dss.Bus.SeqVoltages()
                if len(seq) >= 3 and seq[1] > 0:
                    snap.node_unbalance_pct[nid] = seq[2] / seq[1] * 100
            if max(values) < 0.05:
                if nid in self.export.feeder.energised:
                    snap.dead_nodes.append(nid)
                else:
                    snap.off_nodes.append(nid)

        for bus, site in self.sites.items():
            snap.sites[bus] = self._read_site(bus, site)
        for name in self.switched_banks:
            dss.Capacitors.Name(name)
            snap.banks_on[name] = any(dss.Capacitors.States())

        refs = names.elements
        # lines
        i = dss.Lines.First()
        while i > 0:
            full = f"line.{dss.Lines.Name().lower()}"
            ref = refs.get(full)
            if ref is not None:
                mags = dss.CktElement.CurrentsMagAng()[0::2]
                nph = dss.CktElement.NumPhases()
                cur = max(mags[:nph]) if mags else 0.0
                pw = dss.CktElement.Powers()
                kw_in = sum(pw[0 : 2 * nph : 2]) if pw else 0.0
                if ref.kind == "conductor" and ref.section:
                    rating = dss.Lines.NormAmps() or (ref.rating or 0)
                    pct = cur / rating * 100 if rating else 0.0
                    if pct >= snap.section_loading_pct.get(ref.section, -1):
                        snap.section_loading_pct[ref.section] = pct
                        snap.section_current_a[ref.section] = cur
                if ref.kind in ("switch",) and ref.device:
                    snap.device_current_a[ref.device] = cur
                    if ref.section and dss.CktElement.IsOpen(1, 0):
                        snap.open_switches[ref.device] = ref.section
                if ref.section and names.section_head.get(ref.section) == full:
                    snap.section_flow_kw[ref.section] = kw_in
            i = dss.Lines.Next()
        # transformers
        i = dss.Transformers.First()
        while i > 0:
            full = f"transformer.{dss.Transformers.Name().lower()}"
            ref = refs.get(full)
            if ref is not None and ref.kind == "transformer" and ref.device:
                pw = dss.CktElement.Powers()
                nc = dss.CktElement.NumConductors()
                p = sum(pw[0 : 2 * nc : 2])
                q = sum(pw[1 : 2 * nc : 2])
                kva = math.hypot(p, q)
                rating = ref.rating or dss.Transformers.kVA()
                snap.transformer_loading_pct[ref.device] = kva / rating * 100 if rating else 0.0
                if ref.section and names.section_head.get(ref.section) == full:
                    snap.section_flow_kw[ref.section] = p
            i = dss.Transformers.Next()
        # totals
        losses = dss.Circuit.Losses()
        snap.losses_kw, snap.losses_kvar = losses[0] / 1000, losses[1] / 1000
        total = dss.Circuit.TotalPower()
        snap.source_kw, snap.source_kvar = -total[0], -total[1]
        if self.tap_changer and self.tap_changer.kva:
            dss.Circuit.SetActiveElement("Vsource.source")
            pw = dss.CktElement.Powers()
            nc = dss.CktElement.NumConductors()
            snap.substation_loading_pct = (
                math.hypot(sum(pw[0 : 2 * nc : 2]), sum(pw[1 : 2 * nc : 2])) / self.tap_changer.kva * 100
            )
        i = dss.Loads.First()
        while i > 0:
            pw = dss.CktElement.Powers()  # one terminal: every conductor's P, Q
            if dss.Loads.Name().startswith(BATTERY_PREFIX):  # a battery modelled as a fixed load: + charge, - discharge
                snap.der_kw -= sum(pw[0::2])
            else:
                snap.load_kw += sum(pw[0::2])
                snap.load_kvar += sum(pw[1::2])
            i = dss.Loads.Next()
        for cls in ("PVsystems", "Generators", "Storages"):
            api = getattr(dss, cls, None)
            if api is None:
                continue
            i = api.First()
            while i > 0:
                pw = dss.CktElement.Powers()
                snap.der_kw += -sum(pw[0::2])
                i = api.Next()
        return snap

    @staticmethod
    def _read_site(bus: str, site: Site) -> dict[str, Any]:
        dss.Circuit.SetActiveBus(bus)
        volts = [v / 1000 / site.kv_ln for v in dss.Bus.VMagAngle()[0::2]]
        dss.Circuit.SetActiveElement(site.line)
        amps = max(dss.CktElement.CurrentsMagAng()[0 : 2 * dss.CktElement.NumPhases() : 2], default=0.0)
        return {
            "index": site.index,
            "label": site.label,
            "node": site.node,
            "length_m": round(site.length_m, 1),
            "v_min_pu": min(volts, default=0.0),
            "v_max_pu": max(volts, default=0.0),
            "current_a": amps,
            "loading_pct": amps / site.rating_a * 100 if site.rating_a else 0.0,
            "losses_kw": dss.CktElement.Losses()[0] / 1000,
        }


def section_losses_kw(engine: Engine) -> dict[str, float]:
    """Active losses per platform section (lines and transformers of its chain), in kW, for the last solve."""
    out: dict[str, float] = {}
    for full, ref in engine.names.elements.items():
        if not ref.section or ref.kind not in ("conductor", "switch", "jumper", "transformer", "regulator"):
            continue
        dss.Circuit.SetActiveElement(full)
        out[ref.section] = out.get(ref.section, 0.0) + dss.CktElement.Losses()[0] / 1000
    return out


def engine_version() -> str:
    return dss.Basic.Version().split(";")[0].strip()
