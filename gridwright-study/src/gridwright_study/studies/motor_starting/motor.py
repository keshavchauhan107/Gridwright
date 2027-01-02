"""``motor_starting``: can a motor start at a node without the voltage dipping too much?

Method A (always): locked-rotor snapshot. The starting motor is a load drawing its locked-rotor kVA
(``lr_ratio`` x rated kVA at ``lr_pf``), reduced by the starter: direct-on-line (DOL) as it is, star-delta 1/3,
autotransformer tap^2 (all constant impedance), soft starter a constant current of ``soft_current_limit`` x rated,
variable-frequency drive (VFD) a constant power of ``vfd_current`` x rated at ``vfd_pf``. Regulator taps and
capacitor states are frozen at their pre-start position (a start lasts seconds; controls act after 30 s or more).
Dip per node = (V_before - V_start) / V_before on its worst phase. Limits: dip at the motor bus
(``max_dip_motor_pct``), the motor must be able to accelerate (DOL: ``min_start_voltage_pu`` at its terminals;
every starter: starting torque >= breakaway load torque x ``torque_margin``), dip at other customers' nodes below a
flicker-style limit that depends on ``starts_per_hour``. Starters are tried in the order DOL -> star-delta ->
autotransformer -> soft starter -> VFD, each verified by a solve; the first that meets every limit is recommended.
If DOL fails, a switched starting capacitor at the motor bus is tried as a second option (verified: the start with
it meets the limits, and the bank left in service with no start causes no overvoltage).

Method B (3-phase motors, DOL / star-delta / autotransformer / soft starter): OpenDSS dynamics with ``IndMach012``.
The motor runs at its load in a snapshot, then ``Set mode=dynamics`` and its slip is set to 1; every
``sample_s`` the motor-bus voltage, speed and line current are read, until the motor is up to speed, stalls or
``max_time_s`` passes. Reduced-voltage starters sit behind an ideal starting transformer whose tap is the starter
voltage (star-delta 1/sqrt 3, autotransformer tap, transfer to full voltage at ``transfer_speed``; the soft
starter's tap is adjusted every sample to hold the current limit). Limits of this OpenDSS build, found while
building it (2026-12-13): the integration is explicit and needs a step of 0.5 ms (1-2 ms diverges); the shaft load
is fixed at the motor's electrical input before the start and cannot change during the run, so a pump or fan load
(torque ~ speed^2) is modelled as a constant torque of a third of its full-speed value; the swing equation uses
terminal power, so stator copper losses count as accelerating power (kept small by putting most of the
locked-rotor resistance in the rotor). A VFD changes frequency, which IndMach012 cannot, so it is not simulated.
"""

from __future__ import annotations

import math
import time
from typing import Any

import opendssdirect as dss

from gridwright_study.config import load_defaults
from gridwright_study.core.engine import Engine
from gridwright_study.core.export import terminals
from gridwright_study.core.feeder import SQRT3, Feeder
from gridwright_study.core.overlay import marker
from gridwright_study.core.scenario import Composer
from gridwright_study.core.violations import MAX_PER_RULE, finding
from gridwright_study.errors import EngineError, InvalidRequest
from gridwright_study.model import Target

LADDER = ("dol", "star_delta", "autotransformer", "soft", "vfd")
SIMULATED = ("dol", "star_delta", "autotransformer", "soft")
MOTOR_KEYS = ("efficiency", "pf", "lr_ratio", "lr_pf", "lr_torque_pu", "inertia_h", "load_type", "load_torque_pu")

DEFAULTS: dict[str, Any] = {
    # motor nameplate (typical 4-pole, NEMA design B / IEC design N)
    "efficiency": 0.93,
    "pf": 0.88,
    "lr_ratio": 6.0,  # locked-rotor current / rated current
    "lr_pf": 0.2,  # power factor at locked rotor
    "lr_torque_pu": 1.5,  # locked-rotor torque / rated torque
    "inertia_h": 0.5,  # s, motor and driven load, on the motor's kVA
    "load_type": "quadratic",  # pump or fan; "constant" for conveyors, compressors, crushers
    "load_torque_pu": 1.0,  # load torque at full speed / motor rated torque
    "breakaway_pu": 0.15,  # torque to break a quadratic load away from standstill (friction)
    # limits
    "max_dip_motor_pct": 15.0,  # dip at the motor bus during the start
    "min_start_voltage_pu": 0.80,  # DOL: the motor needs 80 % of its rated voltage to accelerate
    "torque_margin": 1.1,  # starting torque >= breakaway load torque x margin
    "starts_per_hour": 1.0,
    "flicker_limits_pct": {"frequent": 3.0, "hourly": 4.0, "daily": 6.0},  # > 2/h, > 2/day, <= 2/day
    # starters
    "autotransformer_tap": 0.65,
    "soft_current_limit": 3.0,  # x rated current
    "vfd_current": 1.1,  # x rated current drawn from the network
    "vfd_pf": 0.95,
    "vfd_torque_pu": 1.5,  # torque a drive can deliver at start (heavy-duty overload rating)
    "transfer_speed": 0.9,  # star-delta / autotransformer switch to full voltage at 90 % speed
    # method B
    "dynamics": True,
    "step_s": 0.0005,
    "sample_s": 0.02,
    "max_time_s": 10.0,
    "magnetizing_x_pu": 3.0,
}

LEGEND = {
    "title": "Voltage dip during the start",
    "kind": "sequential",
    "unit": "%",
    "worse": "high",
    "stops": [[0, "#e0f3db"], [1, "#a8ddb5"], [3, "#fee08b"], [6, "#fc8d59"], [15, "#d73027"]],
}

LABELS = {
    "dol": "direct-on-line start",
    "star_delta": "star-delta starter",
    "autotransformer": "autotransformer starter",
    "soft": "soft starter",
    "vfd": "variable-frequency drive",
}


def _label(starter: str, p: dict[str, Any]) -> str:
    if starter == "autotransformer":
        return f"autotransformer starter ({float(p['autotransformer_tap']) * 100:.0f} % tap)"
    if starter == "soft":
        return f"soft starter ({float(p['soft_current_limit']):g}x current limit)"
    return LABELS[starter]


# ---------------------------------------------------------------------- solving and reading
def _controls() -> tuple[dict[str, list[float]], dict[str, list[int]]]:
    """Regulator taps and capacitor states as the last solve left them."""
    taps: dict[str, list[float]] = {}
    i = dss.Transformers.First()
    while i > 0:
        row = []
        for w in range(1, dss.Transformers.NumWindings() + 1):
            dss.Transformers.Wdg(w)
            row.append(dss.Transformers.Tap())
        taps[dss.Transformers.Name()] = row
        i = dss.Transformers.Next()
    caps: dict[str, list[int]] = {}
    i = dss.Capacitors.First()
    while i > 0:
        caps[dss.Capacitors.Name()] = list(dss.Capacitors.States())
        i = dss.Capacitors.Next()
    return taps, caps


def _solve_frozen(engine: Engine, frozen: tuple[dict[str, list[float]], dict[str, list[int]]]) -> bool:
    """Snapshot solve with the controls held where the pre-start solve left them."""
    taps, caps = frozen
    for name, row in taps.items():
        dss.Transformers.Name(name)
        for w, tap in enumerate(row, 1):
            dss.Transformers.Wdg(w)
            dss.Transformers.Tap(tap)
    for name, states in caps.items():
        dss.Capacitors.Name(name)
        dss.Capacitors.States(states)
    engine.command("Set mode=snapshot")
    engine.command("Set controlmode=off")
    try:
        dss.Solution.Solve()
    except Exception as exc:
        if "converge" in str(exc).lower():
            return False
        raise EngineError(f"OpenDSS solve failed: {exc}") from exc
    return bool(dss.Solution.Converged())


def _volts(engine: Engine) -> dict[str, dict[str, float]]:
    """Per node, the pu voltage of each phase conductor (1-3)."""
    buses = engine.names.buses
    out: dict[str, dict[str, float]] = {}
    for name, pu in zip(dss.Circuit.AllNodeNames(), dss.Circuit.AllBusMagPu(), strict=False):
        bus, _, ph = name.partition(".")
        nid = buses.get(bus)
        if nid is not None and ph in ("1", "2", "3"):
            out.setdefault(nid, {})[ph] = pu
    return out


def _dips(before: dict[str, dict[str, float]], during: dict[str, dict[str, float]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for n, phases in before.items():
        now = during.get(n)
        if not now:
            continue
        vals = [(vb - now[p]) / vb * 100 for p, vb in phases.items() if vb > 0.05 and p in now]
        if vals:
            out[n] = max(vals)
    return out


# ---------------------------------------------------------------------- the motor
class Motor:
    def __init__(self, feeder: Feeder, node: str, kw: float, p: dict[str, Any], kv: float | None) -> None:
        self.node = node
        self.phases = feeder.node_phases[node]
        n = len(self.phases)
        kv_ln = feeder.node_kv_ln.get(node, feeder.kvll / SQRT3)
        self.node_kv = kv_ln if n == 1 else kv_ln * SQRT3  # nominal of the bus, as the load's kV
        self.kv = float(kv) if kv else self.node_kv
        self.ratio = self.kv / self.node_kv  # motor rated voltage / bus nominal
        if abs(self.ratio - 1) > 0.1:
            raise InvalidRequest(
                f"A {self.kv:g} kV motor cannot be connected to node {node} ({self.node_kv:.3g} kV) without a "
                "transformer; give the node on the motor's voltage level"
            )
        self.kw = kw
        self.eff = float(p["efficiency"])
        self.pf = float(p["pf"])
        self.kva = kw / (self.eff * self.pf)
        self.lr = float(p["lr_ratio"])
        self.lr_pf = float(p["lr_pf"])
        self.lr_torque = float(p["lr_torque_pu"])
        self.h = float(p["inertia_h"])
        self.load_type = str(p["load_type"]).lower()
        if self.load_type not in ("quadratic", "constant"):
            raise InvalidRequest("load_type is 'quadratic' (pump, fan) or 'constant' (conveyor, compressor)")
        self.load_torque = float(p["load_torque_pu"])
        self.breakaway = float(p["breakaway_pu"]) if self.load_type == "quadratic" else self.load_torque
        self.i_rated_a = self.kva / (SQRT3 * self.kv) if n > 1 else self.kva / self.kv

    def info(self) -> dict[str, Any]:
        return {
            "node": self.node,
            "phases": "".join(self.phases),
            "kv": round(self.kv, 4),
            "kw": self.kw,
            "kva": round(self.kva, 2),
            "rated_current_a": round(self.i_rated_a, 1),
            "efficiency": self.eff,
            "pf": self.pf,
            "lr_ratio": self.lr,
            "lr_pf": self.lr_pf,
            "lr_torque_pu": self.lr_torque,
            "inertia_h": self.h,
            "load_type": self.load_type,
            "load_torque_pu": self.load_torque,
            "breakaway_pu": self.breakaway,
        }


def _draw(m: Motor, starter: str, p: dict[str, Any]) -> tuple[float, float, int]:
    """(kVA at rated voltage, pf, OpenDSS load model) the network sees while the motor starts."""
    s_lr = m.lr * m.kva
    if starter == "dol":
        return s_lr, m.lr_pf, 2
    if starter == "star_delta":
        return s_lr / 3, m.lr_pf, 2
    if starter == "autotransformer":
        return s_lr * float(p["autotransformer_tap"]) ** 2, m.lr_pf, 2
    if starter == "soft":
        return float(p["soft_current_limit"]) * m.kva, m.lr_pf, 5
    return float(p["vfd_current"]) * m.kva, float(p["vfd_pf"]), 1


def _start_torque(m: Motor, starter: str, v_motor: float, p: dict[str, Any]) -> float:
    """Torque at standstill (x rated) with the motor's supply at ``v_motor`` pu of its rating."""
    if starter == "dol":
        vm = v_motor
    elif starter == "star_delta":
        vm = v_motor / SQRT3
    elif starter == "autotransformer":
        vm = v_motor * float(p["autotransformer_tap"])
    elif starter == "soft":
        vm = min(v_motor, float(p["soft_current_limit"]) / m.lr)
    else:
        return float(p["vfd_torque_pu"])
    return m.lr_torque * vm * vm


# ---------------------------------------------------------------------- method B: IndMach012 dynamics
def _dynamics(
    engine: Engine,
    m: Motor,
    starter: str,
    p: dict[str, Any],
    frozen: tuple[dict[str, list[float]], dict[str, list[int]]],
    v_before: float,
) -> dict[str, Any]:
    out: dict[str, Any] = {"starter": starter, "label": _label(starter, p), "simulated": False}
    if len(m.phases) != 3:
        out["reason"] = "IndMach012 dynamics is run for three-phase motors only"
        return out
    if starter not in SIMULATED:
        out["reason"] = "a drive changes the motor's frequency, which IndMach012 cannot model; not simulated"
        return out
    names = engine.names
    zlr = 1 / m.lr
    rlr, xlr = zlr * m.lr_pf, zlr * math.sqrt(max(0.0, 1 - m.lr_pf**2))
    rr = min(0.9 * rlr, m.lr_torque * m.eff * m.pf / m.lr**2)  # air-gap torque at standstill = I^2 Rr
    rs = rlr - rr
    t_eq = m.load_torque / 3 if m.load_type == "quadratic" else m.load_torque
    step, sample = float(p["step_s"]), float(p["sample_s"])
    per = max(1, round(sample / step))
    bus = names.bus(m.node)
    term = terminals(m.phases)
    mname = names.unique(f"gs_im_{starter}")
    tname = None
    mbus = bus + term
    if starter != "dol":
        tname = names.unique(f"gs_st_{starter}")
        mb = names.unique(f"gs_mbus_{starter}")
        engine.command(
            f"New Transformer.{tname} phases=3 windings=2 buses=[{bus}{term} {mb}.1.2.3] conns=[wye wye] "
            f"kVs=[{m.kv:.6g} {m.kv:.6g}] kVAs=[{m.kva * 20:.6g} {m.kva * 20:.6g}] XHL=0.05 %loadloss=0.01 "
            "%noloadloss=0 %imag=0"
        )
        mbus = f"{mb}.1.2.3"
    engine.command(
        f"New IndMach012.{mname} phases=3 bus1={mbus} kV={m.kv:.6g} kW={max(t_eq, 0.01) * m.kw / m.eff:.6g} "
        f"kVA={m.kva:.6g} H={m.h:g} MaxSlip=1 conn=wye puRs={rs:.6g} puRr={rr:.6g} puXs={xlr / 2:.6g} "
        f"puXr={xlr / 2:.6g} puXm={float(p['magnetizing_x_pu']):g}"
    )
    out.update(
        method="OpenDSS IndMach012, Set mode=dynamics",
        step_s=step,
        sample_s=sample,
        equivalent_load_torque_pu=round(t_eq, 4),
        # IndMach012 accelerates on terminal power: stator copper losses count as torque at standstill
        standstill_torque_overstated_pct=round(rs / rr * 100, 1),
        params={
            "puRs": round(rs, 5),
            "puRr": round(rr, 5),
            "puXs": round(xlr / 2, 5),
            "puXr": round(xlr / 2, 5),
            "puXm": float(p["magnetizing_x_pu"]),
            "H": m.h,
        },
    )
    try:
        if not _solve_frozen(engine, frozen):
            out["reason"] = "the snapshot with the motor running does not converge"
            return out
        dss.Circuit.SetActiveElement(f"IndMach012.{mname}")
        var_names = dss.CktElement.AllVariableNames()
        k_slip = var_names.index("Slip")
        s_ss = abs(dss.CktElement.AllVariableValues()[k_slip])
        s_end = max(1.5 * s_ss, s_ss + 0.01)
        kv_ln_bus = m.node_kv / SQRT3 * 1000
        kv_ln_mot = m.kv / SQRT3 * 1000
        tap = 1.0
        if starter in ("star_delta", "autotransformer"):
            tap = 1 / SQRT3 if starter == "star_delta" else float(p["autotransformer_tap"])
        elif starter == "soft":
            tap = math.sqrt(float(p["soft_current_limit"]) / m.lr)
        engine.command(f"Set mode=dynamics stepsize={step:g} number={per}")
        engine.command("Set controlmode=off")
        if tname:
            engine.command(f"Edit Transformer.{tname} wdg=2 tap={tap:.6g}")
        engine.command(f"Edit IndMach012.{mname} slip=1")
        t_s: list[float] = []
        v_bus: list[float] = []
        v_mot: list[float] = []
        speed: list[float] = []
        cur: list[float] = []
        t_acc, reason = None, None
        n_max = int(float(p["max_time_s"]) / (per * step))
        window = max(1, round(1.0 / (per * step)))
        for k in range(1, n_max + 1):
            try:
                dss.Solution.Solve()
            except Exception as exc:
                reason = f"the dynamics solve failed: {str(exc)[:120]}"
                break
            t = k * per * step
            dss.Circuit.SetActiveElement(f"IndMach012.{mname}")
            slip = dss.CktElement.AllVariableValues()[k_slip]
            if tname:
                dss.Circuit.SetActiveElement(f"Transformer.{tname}")
            i_line = dss.CktElement.CurrentsMagAng()[0] / m.i_rated_a
            dss.Circuit.SetActiveBus(bus)
            vb = min(dss.Bus.VMagAngle()[0::2][:3]) / kv_ln_bus
            if tname:
                dss.Circuit.SetActiveBus(mbus.split(".", 1)[0])
                vm = min(dss.Bus.VMagAngle()[0::2][:3]) / kv_ln_mot
            else:
                vm = vb / m.ratio
            if not all(math.isfinite(x) for x in (slip, i_line, vb, vm)) or vb > 2:
                reason = "the dynamics run became numerically unstable"
                break
            t_s.append(round(t, 3))
            v_bus.append(round(vb, 4))
            v_mot.append(round(vm, 4))
            speed.append(round(1 - slip, 4))
            cur.append(round(i_line, 3))
            if t_acc is None and slip <= s_end:
                t_acc = t
            if t_acc is not None and t >= t_acc + 0.2:
                break
            if slip > 1.05:
                reason = "the motor stalls: the load torque exceeds the motor's torque and it turns backwards"
                break
            if len(speed) > window and slip > s_end and speed[-1] - speed[-1 - window] < 0.002:
                reason = f"the motor stalls at {(1 - slip) * 100:.0f} % speed"
                break
            if tname and tap < 1.0:
                if starter == "soft":
                    tap = min(1.0, max(0.2, tap * math.sqrt(float(p["soft_current_limit"]) / max(i_line, 1e-6))))
                    engine.command(f"Edit Transformer.{tname} wdg=2 tap={tap:.6g}")
                elif 1 - slip >= float(p["transfer_speed"]):
                    tap = 1.0
                    engine.command(f"Edit Transformer.{tname} wdg=2 tap=1")
        if t_acc is None and reason is None:
            reason = f"not up to speed after {float(p['max_time_s']):g} s"
        vmin = min(v_bus) if v_bus else None
        out.update(
            simulated=bool(t_s) and not (reason or "").startswith("the dynamics"),
            accelerated=t_acc is not None,
            acceleration_time_s=round(t_acc, 2) if t_acc is not None else None,
            running_slip=round(s_ss, 5),
            min_bus_voltage_pu=vmin,
            max_dip_bus_pct=round((v_before - vmin) / v_before * 100, 2) if vmin and v_before > 0 else None,
            min_motor_voltage_pu=min(v_mot) if v_mot else None,
            peak_current_pu=max(cur) if cur else None,
            series={"t_s": t_s, "v_bus_pu": v_bus, "v_motor_pu": v_mot, "speed_pu": speed, "current_pu": cur},
        )
        if reason:
            out["reason"] = reason
        if not out["simulated"]:
            out.pop("accelerated", None)
            out.pop("acceleration_time_s", None)
    finally:
        engine.command("Set mode=snapshot")
        engine.command(f"Edit IndMach012.{mname} enabled=no")
        if tname:
            engine.command(f"Edit Transformer.{tname} enabled=no")
    return out


# ---------------------------------------------------------------------- the study
def _locate(engine: Engine, feeder: Feeder, options: dict[str, Any], kw: float, kv: float | None):
    comp = Composer(engine.export, [], engine)
    own: set[str] = set()
    dist, label = None, None
    if options.get("node"):
        node = comp.nodes_of(Target(node=str(options["node"])))[0][0]
    elif options.get("device"):
        target = Target(device=str(options["device"]))
        nodes, _ = comp.nodes_of(target)
        if not nodes:
            raise InvalidRequest(f"Device {options['device']} has no node to connect a motor to")
        node = nodes[0]
        own = set(comp.loads_of(target))
    elif options.get("place"):
        place = options["place"]
        level = options.get("level") or ("mv" if (kv and kv > 1) or kw > 400 else "any")
        nodes, dist = comp.nodes_of(Target(place=place, level=level), kw)
        node = nodes[0]
        label = place.get("label") if isinstance(place, dict) else None
        if dist is not None and dist > comp.defaults["connection"]["direct_m"]:
            feeder.assume(
                f"motor@{node}",
                "connection_line_m",
                round(dist, 1),
                "connection",
                f"{label or 'the place'} is {dist:.0f} m from the nearest node {node}; the motor is connected at that "
                "node and the line to the place is not modelled, so the dip at the motor is larger than shown",
            )
    else:
        raise InvalidRequest("motor_starting needs options.node, options.place or options.device")
    if node not in feeder.energised:
        raise InvalidRequest(f"Node {node} is not energised with the switches as they are")
    return node, own, dist, label


def run(feeder: Feeder, engine: Engine, options: dict[str, Any], limits: dict[str, float]) -> dict[str, Any]:
    t0 = time.perf_counter()
    given = {k: v for k, v in options.items() if v is not None}
    p = {**DEFAULTS, **(load_defaults().get("motor") or {}), **given}
    try:
        kw = float(options.get("kw") or 0)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest("options.kw must be the motor's rated power in kW") from exc
    if kw <= 0:
        raise InvalidRequest("motor_starting needs options.kw, the motor's rated power in kW")
    kv = float(options["kv"]) if options.get("kv") else None
    node, own_loads, dist, place_label = _locate(engine, feeder, options, kw, kv)
    m = Motor(feeder, node, kw, p, kv)
    assessed = str(options.get("starter") or "dol").lower()
    if assessed not in LADDER:
        raise InvalidRequest(f"starter is one of {', '.join(LADDER)}")
    three = len(m.phases) == 3
    if assessed in ("star_delta", "autotransformer") and not three:
        raise InvalidRequest(
            f"A {LABELS[assessed]} needs a three-phase motor; node {node} has {len(m.phases)} phase(s)"
        )
    defaulted = {k: p[k] for k in MOTOR_KEYS if k not in given}
    if defaulted:
        feeder.assume(
            f"motor@{node}",
            "motor_parameters",
            defaulted,
            "motor",
            "the motor's nameplate and load data were not given; typical values for an induction motor were used",
        )

    sph = float(p["starts_per_hour"])
    fl = p["flicker_limits_pct"]
    if options.get("max_dip_others_pct") is not None:
        lim_o = float(options["max_dip_others_pct"])
    else:
        lim_o = float(fl["frequent"] if sph > 2 else fl["hourly"] if sph > 2 / 24 else fl["daily"])
    lim_m = float(p["max_dip_motor_pct"])
    min_v = float(p["min_start_voltage_pu"])
    margin = float(p["torque_margin"])
    level = float(options.get("load_level") or 1.0)

    base = engine.solve(level)
    if not base.converged:
        return _not_assessed(m, level, "the power flow before the start does not converge")
    frozen = _controls()
    before = _volts(engine)
    v_before = min(before[node].values()) if before.get(node) else 0.0
    if v_before < 0.05:
        return _not_assessed(m, level, f"node {node} has no voltage before the start")

    others: dict[str, int] = {}
    for lname, info in engine.names.loads.items():
        if lname not in own_loads:
            others[info["node"]] = others.get(info["node"], 0) + 1

    names = engine.names
    lname = names.unique("gs_motor_start")
    bus = names.bus(node)
    n = len(m.phases)
    engine.command(
        f"New Load.{lname} phases={n} bus1={bus}{terminals(m.phases, neutral=n < 3)} conn=wye kV={m.kv:.6g} "
        "kW=0.001 kvar=0 model=2 status=fixed vminpu=0.5 vmaxpu=1.5 enabled=no"
    )

    def start(kva: float, pf: float, model: int) -> tuple[bool, dict[str, dict[str, float]]]:
        q = kva * math.sqrt(max(0.0, 1 - pf * pf))
        engine.command(f"Edit Load.{lname} kW={kva * pf:.6g} kvar={q:.6g} model={model} enabled=yes")
        try:
            ok = _solve_frozen(engine, frozen)
            return ok, (_volts(engine) if ok else {})
        finally:
            engine.command(f"Edit Load.{lname} enabled=no")

    def case(starter: str) -> dict[str, Any]:
        kva, pf, model = _draw(m, starter, p)
        ok, during = start(kva, pf, model)
        out: dict[str, Any] = {
            "starter": starter,
            "label": _label(starter, p),
            "starting_kva": round(kva, 1),
            "line_current_pu": round(kva / m.kva, 3),
            "converged": ok,
        }
        if not ok or node not in during:
            out.update(meets=False, accelerates=False, issues=["the power flow does not converge: voltage collapse"])
            return out
        dips = _dips(before, during)
        v_start = min(during[node].values())
        v_motor = v_start / m.ratio
        torque = _start_torque(m, starter, v_motor, p)
        dip_m = dips.get(node, 0.0)
        od = {x: dips[x] for x in others if x in dips}
        worst_o = max(od, key=od.__getitem__) if od else None
        issues = []
        if dip_m > lim_m:
            issues.append(f"motor bus dips {dip_m:.1f} % (limit {lim_m:g} %)")
        acc = torque >= m.breakaway * margin
        if not acc:
            issues.append(f"starting torque {torque:.2f} x rated below the load's {m.breakaway:g} x {margin:g}")
        if starter == "dol" and v_motor < min_v:
            acc = False
            issues.append(f"motor terminals at {v_motor:.3f} pu, below the {min_v:g} pu it needs to accelerate")
        if worst_o is not None and od[worst_o] > lim_o:
            issues.append(f"customers at {worst_o} see a {od[worst_o]:.1f} % dip (limit {lim_o:g} %)")
        out.update(
            dip_motor_pct=round(dip_m, 3),
            motor_bus_pu=round(v_start, 4),
            motor_voltage_pu=round(v_motor, 4),
            start_torque_pu=round(torque, 3),
            accelerates=acc,
            max_dip_others_pct=round(od[worst_o], 3) if worst_o else 0.0,
            max_dip_others_node=worst_o,
            customer_nodes_over_limit=sum(1 for v in od.values() if v > lim_o),
            meets=not issues,
            issues=issues,
        )
        out["_dips"], out["_during"] = dips, during
        return out

    ladder = [s for s in LADDER if three or s not in ("star_delta", "autotransformer")]
    cases = {s: case(s) for s in dict.fromkeys([assessed, *ladder])}
    t_a = time.perf_counter() - t0

    # second option: a switched starting capacitor with a DOL start
    cap = None
    dol = cases["dol"]
    if not dol["meets"] and dol["converged"]:
        cap = _capacitor(engine, m, p, frozen, start, before, others, lim_m, lim_o, min_v, limits, dol, names, bus)

    # method B
    dyn_runs: list[dict[str, Any]] = []
    t_b = time.perf_counter()
    recommended = None
    candidates = [s for s in ladder if cases[s]["meets"]]
    if bool(p["dynamics"]) and str(p["dynamics"]).lower() not in ("false", "0", "no"):
        if assessed in SIMULATED:
            dyn_runs.append(_dynamics(engine, m, assessed, p, frozen, v_before))
            cases[assessed]["dynamics"] = _dyn_brief(dyn_runs[-1])
        for s in candidates:  # the first starter that meets the limits and (if simulated) comes up to speed
            if s in SIMULATED and s != assessed and len(dyn_runs) < 2:
                dyn_runs.append(_dynamics(engine, m, s, p, frozen, v_before))
                cases[s]["dynamics"] = _dyn_brief(dyn_runs[-1])
            run_s = next((r for r in dyn_runs if r["starter"] == s), None)
            if run_s and run_s.get("simulated") and not run_s.get("accelerated"):
                cases[s]["meets"] = False
                cases[s]["issues"].append(f"dynamics: {run_s.get('reason')}")
                continue
            recommended = s
            break
    else:
        recommended = candidates[0] if candidates else None
    t_b = time.perf_counter() - t_b

    a = cases[assessed]
    dips: dict[str, float] = a.pop("_dips", {})
    during: dict[str, dict[str, float]] = a.pop("_during", {})
    for c in cases.values():
        c.pop("_dips", None)
        c.pop("_during", None)
    a_dyn = next((r for r in dyn_runs if r["starter"] == assessed), None)

    findings = _findings(feeder, m, a, a_dyn, dips, others, lim_m, lim_o, min_v, recommended, p)
    rec = cases.get(recommended) if recommended else None
    recs = _recommendations(m, p, cases, recommended, cap, assessed)
    dyn_stalled = bool(a_dyn and a_dyn.get("simulated") and not a_dyn.get("accelerated"))
    can_start = bool(a.get("accelerates")) and not dyn_stalled

    summary: dict[str, Any] = {
        "motor_node": node,
        "motor_kw": kw,
        "motor_kva": round(m.kva, 1),
        "motor_kv": round(m.kv, 4),
        "starter": assessed,
        "starting_kva": a["starting_kva"],
        "dip_motor_pct": a.get("dip_motor_pct"),
        "dip_motor_limit_pct": lim_m,
        "motor_voltage_start_pu": a.get("motor_voltage_pu"),
        "max_dip_others_pct": a.get("max_dip_others_pct"),
        "max_dip_others_node": a.get("max_dip_others_node"),
        "dip_others_limit_pct": lim_o,
        "customer_nodes_over_limit": a.get("customer_nodes_over_limit", 0),
        "can_start": can_start,
        "meets_limits": bool(a["meets"]),
        "recommended_starter": recommended,
        "recommended_dip_motor_pct": rec.get("dip_motor_pct") if rec else None,
        "recommended_dip_others_pct": rec.get("max_dip_others_pct") if rec else None,
        "starting_capacitor_kvar": cap["kvar"] if cap else None,
        "acceleration_time_s": a_dyn.get("acceleration_time_s") if a_dyn else None,
        "dynamics": ("simulated" if a_dyn and a_dyn.get("simulated") else (a_dyn or {}).get("reason", "not run")),
        "load_level": level,
    }
    if dist is not None:
        summary["place_distance_m"] = round(dist, 1)

    rows = []
    for x in sorted(dips, key=lambda k: -dips[k])[:20]:
        mk = marker(feeder, f"node:{x}", "worst", "")
        who = "motor" + (f" + {others[x]}" if others.get(x) else "") if x == node else str(others.get(x, ""))
        rows.append(
            {
                "cells": [
                    x,
                    "MV" if feeder.node_kv_ln.get(x, 0) * SQRT3 > 1.0 else "LV",
                    round(min(before[x].values()), 4),
                    round(min(during[x].values()), 4),
                    round(dips[x], 2),
                    who,
                ],
                "ref": f"node:{x}",
                "lonlat": mk["geometry"]["coordinates"] if mk else None,
            }
        )
    values = [{"id": f"node:{x}", "value": round(v, 3), "label": f"dip {v:.2f}%"} for x, v in dips.items()]
    values += [
        {"id": f"section:{sid}", "value": round(dips[s.downstream], 3), "label": f"dip {dips[s.downstream]:.2f}%"}
        for sid, s in feeder.sections.items()
        if s.downstream in dips
    ]
    tag = f"{kw:g} kW motor, {_label(assessed, p)}"
    if a.get("dip_motor_pct") is not None:
        tag += f": dip {a['dip_motor_pct']:.1f}%"
    marks = [marker(feeder, f"node:{node}", "connection", tag)]
    wo = a.get("max_dip_others_node")
    if wo and wo != node:
        marks.append(marker(feeder, f"node:{wo}", "worst", f"customers: dip {a['max_dip_others_pct']:.1f}%"))
    return {
        "summary": summary,
        "violations": findings,
        "details": {
            "motor": {**m.info(), "place": place_label, "distance_m": round(dist, 1) if dist is not None else None},
            "limits": {
                "max_dip_motor_pct": lim_m,
                "min_start_voltage_pu": min_v,
                "max_dip_others_pct": lim_o,
                "starts_per_hour": sph,
                "torque_margin": margin,
            },
            "voltage_before_pu": round(v_before, 4),
            "starters": [cases[s] for s in dict.fromkeys([assessed, *ladder])],
            "recommended_starter": recommended,
            "starting_capacitor": cap,
            "dynamics": dyn_runs,
            "worst_by_node": {x: round(dips[x], 3) for x in sorted(dips, key=lambda k: -dips[k])[:100]},
            "timings": {"locked_rotor_s": round(t_a, 3), "dynamics_s": round(t_b, 3)},
        },
        "table": {
            "title": "Nodes with the deepest dip during the start",
            "columns": ["Node", "Level", "Before (pu)", "During start (pu)", "Dip (%)", "Customers"],
            "rows": rows,
        },
        "recommendations": recs,
        "overlays": {"voltage_dip": {"values": values, "markers": [x for x in marks if x]}},
        "primary": "voltage_dip",
        "level": level,
    }


def _dyn_brief(r: dict[str, Any]) -> dict[str, Any]:
    return {
        k: r.get(k) for k in ("simulated", "accelerated", "acceleration_time_s", "max_dip_bus_pct", "reason") if k in r
    }


def _capacitor(engine, m, p, frozen, start, before, others, lim_m, lim_o, min_v, limits, dol, names, bus):
    """Smallest switched capacitor at the motor bus that lets a DOL start meet every limit, verified."""
    q_lr = dol["starting_kva"] * math.sqrt(max(0.0, 1 - m.lr_pf**2))
    stepk = 50.0 if m.kv < 1.0 else 150.0
    sizes = sorted({max(stepk, math.ceil(k * q_lr / stepk) * stepk) for k in (0.25, 0.5, 0.75)})
    cname = names.unique("gs_start_cap")
    n = len(m.phases)
    kv = m.kv
    engine.command(
        f"New Capacitor.{cname} phases={n} bus1={bus}{terminals(m.phases)} kvar={sizes[0]:g} kV={kv:.6g} "
        "conn=wye enabled=no"
    )
    kva, pf, model = _draw(m, "dol", p)
    found = None
    try:
        for kvar in sizes:
            engine.command(f"Edit Capacitor.{cname} kvar={kvar:g} enabled=yes")
            frozen_on = (frozen[0], {**frozen[1], cname: [1]})
            ok, during = start(kva, pf, model)
            if not ok or m.node not in during:
                continue
            dips = _dips(before, during)  # switched in with the motor: dip against the voltage before both
            dip_m = dips.get(m.node, 0.0)
            v_motor = min(during[m.node].values()) / m.ratio
            od = [dips[x] for x in others if x in dips]
            if dip_m > lim_m or v_motor < min_v or (od and max(od) > lim_o):
                continue
            if m.lr_torque * v_motor**2 < m.breakaway * float(p["torque_margin"]):
                continue
            if not _solve_frozen(engine, frozen_on):  # left in service with no start
                continue
            vmax = max((v for ph in _volts(engine).values() for v in ph.values()), default=0.0)
            if vmax > limits["vmax_pu"]:
                continue
            found = {
                "kvar": kvar,
                "dip_motor_pct": round(dip_m, 3),
                "max_dip_others_pct": round(max(od), 3) if od else 0.0,
                "motor_voltage_pu": round(v_motor, 4),
                "max_voltage_without_start_pu": round(vmax, 4),
                "tried_kvar": sizes,
            }
            break
    finally:
        engine.command(f"Edit Capacitor.{cname} enabled=no")
    return found


def _findings(feeder, m, a, a_dyn, dips, others, lim_m, lim_o, min_v, recommended, p) -> list[dict[str, Any]]:
    code = feeder.code
    fix = (
        f"Use a {_label(recommended, p)}"
        if recommended and recommended != a["starter"]
        else "Supply the motor from a stronger point (larger transformer, a medium-voltage connection) or reinforce "
        "the path to it"
    )
    what = f"Starting the {m.kw:g} kW motor at {m.node} ({_label(a['starter'], p)})"
    out = []
    if not a["converged"]:
        out.append(
            finding(
                "STUDY-MS-001",
                "error",
                "Motor start collapses the voltage",
                f"{what}: the power flow does not converge",
                code,
                [f"node:{m.node}"],
                suggestion=fix,
            )
        )
        return out
    if a["dip_motor_pct"] > lim_m:
        out.append(
            finding(
                "STUDY-MS-001",
                "error",
                "Voltage dip at the motor too deep",
                f"{what} dips its bus by {a['dip_motor_pct']:.1f}% (limit {lim_m:g}%)",
                code,
                [f"node:{m.node}"],
                value=a["dip_motor_pct"],
                limit=lim_m,
                suggestion=fix,
            )
        )
    dyn_fail = a_dyn and a_dyn.get("simulated") and not a_dyn.get("accelerated")
    if not a["accelerates"] or dyn_fail:
        why = (
            f"the motor terminals fall to {a['motor_voltage_pu']:.3f} pu (it needs {min_v:g} pu)"
            if a["starter"] == "dol" and a["motor_voltage_pu"] < min_v
            else f"starting torque {a['start_torque_pu']:.2f} x rated against a {m.breakaway:g} x rated load"
            if not a["accelerates"]
            else f"the dynamic simulation shows {a_dyn.get('reason')}"
        )
        out.append(
            finding(
                "STUDY-MS-001",
                "error",
                "Motor cannot accelerate",
                f"{what}: {why}",
                code,
                [f"node:{m.node}"],
                value=a["motor_voltage_pu"],
                limit=min_v,
                suggestion=fix,
            )
        )
    over = sorted(((dips[x], x) for x in others if dips.get(x, 0) > lim_o), reverse=True)
    for v, x in over[:MAX_PER_RULE]:
        out.append(
            finding(
                "STUDY-MS-002",
                "warning",
                "Voltage dip at customers during the motor start",
                f"Customers at {x} see a {v:.1f}% dip when the {m.kw:g} kW motor at {m.node} starts (limit {lim_o:g}%)",
                code,
                [f"node:{x}"],
                value=v,
                limit=lim_o,
                suggestion=fix,
            )
        )
    return out


def _recommendations(m, p, cases, recommended, cap, assessed) -> list[dict[str, Any]]:
    running = {
        "op": "add_load",
        "at": {"node": m.node},
        "kva": round(m.kva, 1),
        "pf": m.pf,
        "phases": "".join(m.phases),
        "consumer_class": "industrial",
    }
    a = cases[assessed]
    recs = []
    if recommended:
        c = cases[recommended]
        title = (
            f"A direct-on-line start of the {m.kw:g} kW motor at {m.node} is within limits"
            if recommended == "dol"
            else f"Start the {m.kw:g} kW motor at {m.node} with a {_label(recommended, p)}"
        )
        recs.append(
            {
                "title": title,
                "rank": 1,
                "starter": recommended,
                "effect": {
                    "dip_motor_pct": round(c["dip_motor_pct"] - a.get("dip_motor_pct", c["dip_motor_pct"]), 3),
                    "max_dip_others_pct": round(
                        c["max_dip_others_pct"] - a.get("max_dip_others_pct", c["max_dip_others_pct"]), 3
                    ),
                },
                "scenario": {
                    "name": f"{m.kw:g} kW motor ({_label(recommended, p)})",
                    "edits": [{**running, "label": f"{m.kw:g} kW motor, {_label(recommended, p)}"}],
                },
                "note": "The starter is equipment at the motor; the scenario adds the motor's running load",
            }
        )
    if cap:
        recs.append(
            {
                "title": f"Or start it direct on line with a {cap['kvar']:g} kvar capacitor at {m.node}, switched in "
                "for the start",
                "rank": len(recs) + 1,
                "starter": "dol",
                "effect": {
                    "dip_motor_pct": round(cap["dip_motor_pct"] - cases["dol"]["dip_motor_pct"], 3),
                    "max_dip_others_pct": round(cap["max_dip_others_pct"] - cases["dol"]["max_dip_others_pct"], 3),
                },
                "scenario": {
                    "name": f"{m.kw:g} kW motor with a starting capacitor",
                    "edits": [
                        {**running, "label": f"{m.kw:g} kW motor, direct-on-line"},
                        {"op": "add_capacitor", "at": {"node": m.node}, "kvar": cap["kvar"]},
                    ],
                },
                "note": "Verified switched in with the motor; left in service without a start it keeps every node "
                f"at or below {cap['max_voltage_without_start_pu']:.3f} pu",
            }
        )
    return recs


def _not_assessed(m: Motor, level: float, why: str) -> dict[str, Any]:
    return {
        "summary": {"assessed": False, "reason": why, "motor_node": m.node, "motor_kw": m.kw},
        "violations": [],
        "details": {"motor": m.info()},
        "table": {
            "title": "Nodes with the deepest dip during the start",
            "columns": ["Node", "Level", "Before (pu)", "During start (pu)", "Dip (%)", "Customers"],
            "rows": [],
        },
        "recommendations": [],
        "overlays": {},
        "primary": "voltage",
        "level": level,
    }
