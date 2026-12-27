"""``protection_coordination``: time-current coordination of series protective devices (docs/studies/
protection-coordination.md).

1. One power flow (peak load current through each device, for the relay pickup rule) and one
   ``Solve mode=faultstudy`` (fault currents at every bus, :func:`protection.bus_faults`).
2. Every closed, energised breaker, recloser and fuse gets a time-current curve
   (:mod:`gridwright_study.core.tcc`). The data
   carries no curves (``tcc_setting`` is ``"0"`` or ``"DEFAULT"``), so unless ``options.settings`` or the device's
   attributes give one: a fuse is an EEI-NEMA link (``protection.fuse_curve``, K) of the smallest standard size at
   or above its rating; a breaker's relay is IEC standard inverse, pickup by the protection study's rule (1.5 x peak
   load current, at least 50 A), TMS ``relay_dial`` (0.1), plus the breaker's interrupting time; a recloser runs the
   fast ``A`` and delayed ``D`` curves on the same pickup. Every choice is an assumption in the result.
3. Pairs: each device and the next protective device upstream of it on the energised radial tree. At the largest and
   the smallest bolted fault at the downstream device (currents referred through a transformer when the pair spans
   one):

   * upstream relay or recloser: ``t_up - t_down >= CTI`` (0.3 s between relays, 0.2 s above a fuse; ``t_down`` is
     the relay's operating time, or the fuse's total clearing time);
   * upstream fuse: the downstream clearing time must stay within ``fuse_fuse_ratio`` (75 %) of the upstream link's
     minimum melting time.

   Margin (s) = the slack over that requirement; below 0 -> STUDY-TCC-001.
4. Every device must clear the smallest bolted fault in its zone (to the next device, at its own voltage level) within
   ``max_clearing_s`` (2 s) -> otherwise STUDY-TCC-002.
5. Suggested grading: from the bottom up, the smallest time dial of each relay that coordinates with everything below
   it (with the children already graded). Reported in ``details.suggested_settings`` and the finding suggestions;
   there is no scenario edit for relay settings, so it is not a recommendation edit.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Any

import opendssdirect as dss

from gridwright_study.config import load_defaults
from gridwright_study.core.engine import Engine
from gridwright_study.core.feeder import SQRT3, Feeder
from gridwright_study.core.overlay import marker
from gridwright_study.core.tcc import (
    FUSE_TABLES,
    IEC,
    RECLOSER_TABLES,
    FuseLink,
    RelayCurve,
    TableCurve,
    family,
    fuse_link,
    points,
)
from gridwright_study.core.violations import finding
from gridwright_study.studies.protection_adequacy.protection import PROTECTIVE, BusFault, bus_faults

DEFAULTS: dict[str, Any] = {
    "relay_curve": "iec_si",  # breaker relay without settings
    "relay_dial": 0.1,  # TMS of an IEC curve without settings
    "ieee_dial": 1.0,  # TD of an IEEE curve without settings
    "breaker_interrupting_s": 0.05,  # breaker opening + arc extinction after the relay trips
    "recloser_fast": "recloser_a",
    "recloser_slow": "recloser_d",
    "fuse_arcing_s": 0.013,  # total clearing = maximum melt + arcing
    "max_multiple": 20,  # inverse curves are flat above 20 x pickup
    "cti_relay_relay_s": 0.3,
    "cti_fuse_relay_s": 0.2,
    "fuse_fuse_ratio": 0.75,  # downstream clearing <= 75 % of upstream minimum melt
    "max_clearing_s": 2.0,  # STUDY-TCC-002
    "dial_min": 0.05,
    "dial_step": 0.01,
    "dial_max_iec": 1.0,
    "dial_max_ieee": 15.0,
    "curve_points": 30,
    "chart_pairs": 5,
}
SETTING_KEYS = (
    "curve",
    "tcc_curve",
    "fast_curve",
    "tms",
    "time_dial",
    "dial",
    "pickup_a",
    "phase_pickup_a",
    "instantaneous_a",
    "link",
    "fuse_type",
    "rated_current_a",
)
TABLE_COLUMNS = ["Downstream", "Upstream", "Fault (kA)", "t down (s)", "t up (s)", "Margin (s)", "Needs", "Status"]


def config(options: dict[str, Any]) -> dict[str, Any]:
    """DEFAULTS < ``defaults/assumptions.yaml#tcc`` < request options of the same name."""
    cfg = {**DEFAULTS, **(load_defaults().get("tcc") or {})}
    cfg.update({k: v for k, v in options.items() if k in DEFAULTS and v is not None})
    return cfg


@dataclass
class PDev:
    uid: str
    type: str
    section: str
    up_node: str
    node: str  # downstream node of its section (start of its zone)
    bus: str  # DSS bus it sits on (upstream side)
    kv_ln: float
    curve: Any  # RelayCurve | TableCurve | FuseLink: the curve it clears on (delayed curve for a recloser)
    fast: TableCurve | None = None
    assumed: bool = True
    parent: str | None = None
    children: list[str] = field(default_factory=list)
    depth: int = 0


@dataclass
class ProtModel:
    devices: dict[str, PDev]
    faults: dict[str, BusFault]
    cover: dict[str, str | None]  # energised node -> device that clears a fault there (None: above every device)
    node_bus: dict[str, str]


def imin_bolted(bf: BusFault) -> float:
    vals = [x for x in (bf.i3, bf.ill, bf.ilg) if x > 0]
    return min(vals) if vals else 0.0


def _num(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _given(feeder: Feeder, dev: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
    """Settings found for a device: equipment params < device attributes < ``options.settings``."""
    uid = f"{dev['type']}:{dev['id']}"
    item = feeder.item(dev) or {}
    out: dict[str, Any] = {}
    for src in (item.get("params") or {}, dev.get("attributes") or {}):
        out.update({k: src[k] for k in SETTING_KEYS if src.get(k) not in (None, "")})
    by_dev = options.get("settings") or {}
    out.update(by_dev.get(uid) or by_dev.get(dev["id"]) or {})
    return out


def _interrupting_s(feeder: Feeder, dev: dict[str, Any], cfg: dict[str, Any]) -> float:
    uid = f"{dev['type']}:{dev['id']}"
    raw = _num(((feeder.item(dev) or {}).get("params") or {}).get("interrupting_time_s"))
    if raw and raw > 0:
        if raw > 1.0:  # CYME stores milliseconds there (50 = 50 ms)
            feeder.assume(
                uid,
                "interrupting_time_s",
                raw / 1000,
                "tcc.breaker_interrupting_s",
                f"interrupting_time_s {raw:g} read as milliseconds",
            )
            return raw / 1000
        return raw
    val = float(cfg["breaker_interrupting_s"])
    feeder.assume(uid, "interrupting_time_s", val, "tcc.breaker_interrupting_s", "no breaker interrupting time")
    return val


def _pickup(feeder: Feeder, uid: str, given: dict[str, Any], load_a: float) -> float:
    """The protection study's pickup rule (``protection_adequacy.protection._pickups``) for the phase element."""
    val = _num(given.get("pickup_a") or given.get("phase_pickup_a"))
    if val and val > 0:
        return val
    d = load_defaults()["protection"]
    val = max(float(d["relay_pickup_factor"]) * load_a, float(d.get("relay_pickup_min_a", 50)))
    feeder.assume(
        uid,
        "phase_pickup_a",
        round(val),
        "protection.relay_pickup_factor",
        f"no relay settings: {d['relay_pickup_factor']} x peak load current {load_a:.0f} A",
    )
    return val


def _relay(fam: str, pickup: float, given: dict[str, Any], cfg: dict[str, Any], breaker_s: float) -> RelayCurve:
    dial = _num(given.get("tms") or given.get("time_dial") or given.get("dial"))
    if not dial or dial <= 0:
        dial = float(cfg["relay_dial"] if fam in IEC else cfg["ieee_dial"])
    inst = _num(given.get("instantaneous_a"))
    return RelayCurve(fam, pickup, dial, breaker_s, float(cfg["max_multiple"]), inst if inst and inst > 0 else None)


def device_curve(
    feeder: Feeder, dev: dict[str, Any], load_a: float, options: dict[str, Any], cfg: dict[str, Any]
) -> tuple[Any, TableCurve | None, bool]:
    """(clearing curve, fast curve of a recloser, assumed?) for one device; every default is an assumption."""
    uid = f"{dev['type']}:{dev['id']}"
    given = _given(feeder, dev, options)
    attrs = dev.get("attributes") or {}
    tcc_note = f"tcc_setting {attrs.get('tcc_setting')!r}" if attrs.get("tcc_setting") is not None else "no curve"
    if dev["type"] == "fuse":
        rated = _num(given.get("rated_current_a")) or _num((feeder.item(dev) or {}).get("rated_current_a"))
        if not rated or rated <= 0:
            rated = float(load_defaults()["protection"].get("fuse_rated_a", 100))
            feeder.assume(uid, "rated_current_a", rated, "protection.fuse_rated_a", "fuse without a rating")
        kind_given = str(given.get("link") or given.get("fuse_type") or given.get("curve") or "").strip().upper()
        letter = kind_given[-1:]
        kind_given = letter if letter in FUSE_TABLES else ""
        kind = kind_given or str(cfg.get("fuse_curve") or load_defaults()["protection"].get("fuse_curve", "K"))
        link, note = fuse_link(rated, kind)
        link.arcing_s = float(cfg["fuse_arcing_s"])
        if not kind_given:
            why = f"no time-current curve in the data ({tcc_note})"
            if letter:
                why = f"no published table for type {letter} links"
            feeder.assume(
                uid,
                "tcc_curve",
                link.label,
                "protection.fuse_curve",
                f"{why}: EEI-NEMA {link.kind} link by its rating {rated:g} A" + (f"; {note}" if note else ""),
            )
        return link, None, not kind_given
    pickup = _pickup(feeder, uid, given, load_a)
    if dev["type"] == "recloser":
        fast_name = family(given.get("fast_curve")) or str(cfg["recloser_fast"])
        slow_name = family(given.get("curve") or given.get("tcc_curve")) or str(cfg["recloser_slow"])
        assumed = not (given.get("curve") or given.get("tcc_curve"))
        fast = TableCurve(fast_name if fast_name in RECLOSER_TABLES else "recloser_a", pickup)
        slow: Any
        if slow_name in RECLOSER_TABLES:
            slow = TableCurve(slow_name, pickup, floor=fast)
        else:
            slow = _relay(slow_name, pickup, given, cfg, 0.0)
        if assumed:
            feeder.assume(
                uid,
                "tcc_curve",
                f"{fast.label}; then {slow.label}",
                "tcc.recloser_slow",
                f"no recloser curves in the data ({tcc_note})",
            )
        return slow, fast, assumed
    fam = family(given.get("curve") or given.get("tcc_curve"))
    fam = fam if fam and fam not in RECLOSER_TABLES else None
    has_dial = bool(_num(given.get("tms") or given.get("time_dial") or given.get("dial")))
    relay = _relay(fam or str(cfg["relay_curve"]), pickup, given, cfg, _interrupting_s(feeder, dev, cfg))
    if not (fam and has_dial):
        feeder.assume(
            uid, "tcc_curve", relay.label, "tcc.relay_curve", f"no relay curve or time dial in the data ({tcc_note})"
        )
    return relay, None, not (fam and has_dial)


def build_model(feeder: Feeder, engine: Engine, options: dict[str, Any], cfg: dict[str, Any]) -> ProtModel:
    """Devices with their curves, the fault study, the device tree and which device clears each node."""
    prot = load_defaults()["protection"]
    peak = engine.solve(float(options.get("load_level") or 1.0))
    engine.command("Solve mode=faultstudy")
    faults = bus_faults(float(prot.get("fault_resistance_ohm", 20)))
    names = engine.names
    devices: dict[str, PDev] = {}
    # by (type, id): device ids are unique per type only (a fuse and a cable can share one), so feeder.devices
    # (keyed by id) may hold the other element
    by_key = {(d["type"], d["id"]): d for d in feeder.raw.get("devices", [])}
    for full, ref in names.elements.items():
        if ref.kind != "switch" or not ref.device or ref.device.split(":", 1)[0] not in PROTECTIVE:
            continue
        dev = by_key.get(tuple(ref.device.split(":", 1)))  # type: ignore[arg-type]
        if dev is None:
            continue
        sec = feeder.sections[dev["section_id"]]
        if not sec.energised or not sec.upstream or not sec.downstream or dev.get("state") == "open":
            continue
        dss.Circuit.SetActiveElement(full)
        bus = dss.CktElement.BusNames()[0].split(".", 1)[0].lower()
        bf = faults.get(bus)
        kv = bf.kv_ln if bf else feeder.node_kv_ln.get(sec.upstream, feeder.kvll / SQRT3)
        curve, fast, assumed = device_curve(feeder, dev, peak.device_current_a.get(ref.device, 0.0), options, cfg)
        devices[ref.device] = PDev(
            ref.device, dev["type"], sec.id, sec.upstream, sec.downstream, bus, kv, curve, fast, assumed
        )

    # the energised radial tree: the feeding section of each node is the one from the earliest node in BFS order
    rank = {n: i for i, n in enumerate(feeder.order)}
    edge_of: dict[str, str] = {}
    for s in feeder.sections.values():
        if not (s.energised and s.upstream and s.downstream) or rank.get(s.upstream, 1 << 30) >= rank.get(
            s.downstream, -1
        ):
            continue
        cur = edge_of.get(s.downstream)
        if cur is None or rank[feeder.sections[cur].upstream or ""] > rank[s.upstream]:
            edge_of[s.downstream] = s.id
    by_sec: dict[str, list[str]] = {}
    for sec in feeder.sections.values():
        for d in sec.devices:
            uid = f"{d['type']}:{d['id']}"
            if uid in devices:
                by_sec.setdefault(sec.id, []).append(uid)
    cover: dict[str, str | None] = {feeder.head: None}
    for n in feeder.order:
        sid = edge_of.get(n)
        if sid is None:
            continue
        devs = by_sec.get(sid)
        cover[n] = devs[-1] if devs else cover.get(feeder.sections[sid].upstream or "")
    for devs in by_sec.values():
        for i, uid in enumerate(devs):
            dv = devices[uid]
            dv.parent = devs[i - 1] if i else cover.get(dv.up_node)
    for dv in devices.values():
        if dv.parent:
            devices[dv.parent].children.append(dv.uid)
    for dv in devices.values():
        p, depth = dv.parent, 0
        while p and depth < 10_000:
            depth += 1
            p = devices[p].parent
        dv.depth = depth
    return ProtModel(devices, faults, cover, dict(names.node_bus))


# ---------------------------------------------------------------------------------------------- pair checks
def _short(t: str) -> str:
    return {"breaker": "relay"}.get(t, t)


def _ratio(down: PDev, up: PDev) -> float:
    """Current at the upstream device per amp at the downstream one (turns ratio when a transformer lies between)."""
    if up.kv_ln > 0 and abs(down.kv_ln - up.kv_ln) > 0.05 * up.kv_ln:
        return down.kv_ln / up.kv_ln
    return 1.0


def _times(down: PDev, up: PDev, dc: Any, uc: Any, amps: float, cfg: dict[str, Any]) -> dict[str, Any]:
    """Operating times of a pair at ``amps`` through the downstream device, and the margin over the requirement."""
    i_up = amps * _ratio(down, up)
    if isinstance(uc, FuseLink):
        t_up = uc.min_melt(i_up)
        t_down = dc.time(amps)
        k = float(cfg["fuse_fuse_ratio"])
        need = f"<= {k:.0%} of melt"
        if math.isinf(t_down) and math.isinf(t_up):
            margin = math.nan
        elif math.isinf(t_up):
            margin = math.inf
        else:
            margin = k * t_up - t_down
    else:
        t_up = uc.relay_time(i_up)
        if isinstance(dc, FuseLink):
            t_down, cti = dc.total_clear(amps), float(cfg["cti_fuse_relay_s"])
        else:
            t_down, cti = dc.relay_time(amps), float(cfg["cti_relay_relay_s"])
        need = f"CTI {cti:g} s"
        margin = math.nan if math.isinf(t_down) and math.isinf(t_up) else t_up - t_down - cti
    return {"i_a": round(amps), "t_down_s": _r(t_down), "t_up_s": _r(t_up), "margin": margin, "need": need}


def _r(x: float, nd: int = 4) -> float | None:
    return round(x, nd) if math.isfinite(x) else None


def evaluate_pair(model: ProtModel, d: str, curves: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any] | None:
    down = model.devices[d]
    up = model.devices[down.parent or ""]
    bf = model.faults.get(down.bus)
    if bf is None or bf.imax <= 0:
        return None
    at = {
        "max": _times(down, up, curves[d], curves[up.uid], bf.imax, cfg),
        "min": _times(down, up, curves[d], curves[up.uid], imin_bolted(bf), cfg),
    }
    live = {k: v for k, v in at.items() if not math.isnan(v["margin"])}
    if not live:
        worst_at, margin, status = "max", math.nan, "no_trip"
    else:
        worst_at = min(live, key=lambda k: live[k]["margin"])
        margin = live[worst_at]["margin"]
        status = "ok" if margin >= 0 else "miscoordinated"
    for v in at.values():
        v["margin_s"] = _r(v.pop("margin"))
    return {
        "downstream": d,
        "upstream": up.uid,
        "kind": f"{_short(down.type)}-{_short(up.type)}",
        "i_max_a": round(bf.imax),
        "i_min_a": round(imin_bolted(bf)),
        "current_ratio": round(_ratio(down, up), 5),
        "at_max": at["max"],
        "at_min": at["min"],
        "worst_at": worst_at,
        "margin": margin,
        "needs": at[worst_at]["need"],
        "status": status,
    }


def grade(model: ProtModel, cfg: dict[str, Any]) -> dict[str, Any]:
    """Bottom-up: the smallest dial of each relay that coordinates with every (already graded) device below it."""
    curves = {u: dv.curve for u, dv in model.devices.items()}
    step, lo = float(cfg["dial_step"]), float(cfg["dial_min"])
    for up in sorted(model.devices.values(), key=lambda x: -x.depth):
        if not isinstance(up.curve, RelayCurve) or not up.children:
            continue
        need = 0.0
        for c in up.children:
            child = model.devices[c]
            bf = model.faults.get(child.bus)
            if bf is None:
                continue
            for amps in (bf.imax, imin_bolted(bf)):
                unit = up.curve.unit_time(amps * _ratio(child, up))
                cc = curves[c]
                if isinstance(cc, FuseLink):
                    t_c, cti = cc.total_clear(amps), float(cfg["cti_fuse_relay_s"])
                else:
                    t_c, cti = cc.relay_time(amps), float(cfg["cti_relay_relay_s"])
                if math.isfinite(unit) and unit > 0 and math.isfinite(t_c):
                    need = max(need, (t_c + cti) / unit)
        dial = max(lo, math.ceil(need / step - 1e-9) * step) if need > 0 else up.curve.dial
        curves[up.uid] = replace(up.curve, dial=round(dial, 4))
    return curves


def _bigger_link(down: PDev, up: PDev, link: FuseLink, cfg: dict[str, Any], bf: BusFault) -> str | None:
    for size in sorted(FUSE_TABLES[link.kind]):
        if size <= link.rating:
            continue
        cand = FuseLink(link.kind, size, link.arcing_s)
        ok = all(_times(down, up, down.curve, cand, amps, cfg)["margin"] >= 0 for amps in (bf.imax, imin_bolted(bf)))
        if ok:
            return cand.label
    return None


# ------------------------------------------------------------------------------------------------------ run
def run(feeder: Feeder, engine: Engine, options: dict[str, Any], limits: dict[str, float]) -> dict[str, Any]:
    cfg = config(options)
    model = build_model(feeder, engine, options, cfg)
    devs = model.devices
    curves = {u: dv.curve for u, dv in devs.items()}
    pairs = [p for u, dv in sorted(devs.items()) if dv.parent for p in [evaluate_pair(model, u, curves, cfg)] if p]
    graded = grade(model, cfg)
    after = [evaluate_pair(model, p["downstream"], graded, cfg) for p in pairs]
    suggested = []
    for u, dv in sorted(devs.items()):
        c, g = dv.curve, graded[u]
        if isinstance(c, RelayCurve) and abs(g.dial - c.dial) > 1e-9:
            top = float(cfg["dial_max_iec"] if c.family in IEC else cfg["dial_max_ieee"])
            suggested.append(
                {
                    "device": u,
                    "curve": c.family,
                    "pickup_a": round(c.pickup_a),
                    "dial_now": c.dial,
                    "dial_suggested": g.dial,
                    "within_range": g.dial <= top,
                }
            )
    sugg_by = {s["device"]: s for s in suggested}
    code = feeder.code
    findings: list[dict[str, Any]] = []
    bad = sorted((p for p in pairs if p["status"] == "miscoordinated"), key=lambda p: p["margin"])
    for p in bad[:200]:
        d, u = devs[p["downstream"]], devs[p["upstream"]]
        w = p["at_" + p["worst_at"]]
        t_d = "does not operate" if w["t_down_s"] is None else f"clears in {w['t_down_s']:.3f} s"
        t_u = "does not operate" if w["t_up_s"] is None else f"operates in {w['t_up_s']:.3f} s"
        upstream_first = w["t_up_s"] is not None and (w["t_down_s"] is None or w["t_up_s"] <= w["t_down_s"])
        if isinstance(u.curve, FuseLink):
            big = _bigger_link(d, u, u.curve, cfg, model.faults[d.bus])
            tip = f"Use a {big} upstream or a smaller link downstream" if big else "Use a smaller link downstream"
        elif u.uid in sugg_by:
            tip = f"Raise the time dial of {u.uid} to {sugg_by[u.uid]['dial_suggested']:g}"
        else:
            tip = "Raise the upstream time dial or pickup, or use a faster downstream device"
        findings.append(
            finding(
                "STUDY-TCC-001",
                "error" if upstream_first else "warning",
                "Protection not coordinated",
                f"{d.uid} {t_d} and upstream {u.uid} {t_u} at {w['i_a'] / 1000:.2f} kA ({p['worst_at']} fault): "
                + (f"margin {p['margin']:+.3f} s, " if math.isfinite(p["margin"]) else "")
                + f"needs {p['needs']}"
                + (" (curves assumed)" if d.assumed or u.assumed else ""),
                code,
                [d.uid, u.uid],
                value=round(p["margin"], 3) if math.isfinite(p["margin"]) else -99.0,
                limit=0.0,
                suggestion=tip,
            )
        )

    # STUDY-TCC-002: clearing time at the smallest bolted fault in the zone (own voltage level)
    zones: dict[str, list[str]] = {}
    for n, u in model.cover.items():
        if u:
            zones.setdefault(u, []).append(n)
    dev_rows: dict[str, dict[str, Any]] = {}
    slow: list[tuple[float, str, str, float]] = []
    lim_t = float(options.get("max_clearing_s") or cfg["max_clearing_s"])
    for u, dv in sorted(devs.items()):
        weakest, where = math.inf, dv.node
        for n in zones.get(u, []):
            bf = model.faults.get((model.node_bus.get(n) or "").lower())
            if bf is None or abs(bf.kv_ln - dv.kv_ln) > 0.05 * dv.kv_ln:
                continue
            i = imin_bolted(bf)
            if 0 < i < weakest:
                weakest, where = i, n
        own = model.faults.get(dv.bus)
        t_min = dv.curve.time(weakest) if math.isfinite(weakest) else math.nan
        dev_rows[u] = {
            "type": dv.type,
            "curve": dv.curve.label,
            "fast_curve": dv.fast.label if dv.fast else None,
            "assumed": dv.assumed,
            "upstream": dv.parent,
            "kv_ll": round(dv.kv_ln * SQRT3, 3),
            "i_max_a": round(own.imax) if own else None,
            "zone_min_fault_a": round(weakest) if math.isfinite(weakest) else None,
            "zone_min_fault_node": where,
            "t_at_zone_min_s": _r(t_min) if not math.isnan(t_min) else None,
        }
        if not math.isnan(t_min) and t_min > lim_t:
            slow.append((t_min, u, where, weakest))
    for t_min, u, where, i in sorted(slow, reverse=True)[:200]:
        findings.append(
            finding(
                "STUDY-TCC-002",
                "warning",
                "Slow fault clearing",
                f"{u} "
                + ("does not operate" if math.isinf(t_min) else f"takes {t_min:.2f} s")
                + f" to clear the smallest fault in its zone ({i:.0f} A at {where}); limit {lim_t:g} s",
                code,
                [u, f"node:{where}"],
                value=round(t_min, 3) if math.isfinite(t_min) else 999.0,
                limit=lim_t,
                suggestion="Lower the pickup, use a faster curve or a smaller link, or add a device part-way along",
            )
        )

    # table, overlay, charts
    ordered = sorted(pairs, key=lambda p: p["margin"] if not math.isnan(p["margin"]) else 1e9)
    rows = []
    for p in ordered[:60]:
        w = p["at_" + p["worst_at"]]
        mk = marker(feeder, p["downstream"], "failing_device", "")
        rows.append(
            {
                "cells": [
                    p["downstream"],
                    p["upstream"],
                    round(w["i_a"] / 1000, 3),
                    w["t_down_s"],
                    w["t_up_s"],
                    _r(p["margin"], 3),
                    p["needs"],
                    p["status"],
                ],
                "ref": p["downstream"],
                "lonlat": mk["geometry"]["coordinates"] if mk else None,
            }
        )
    values = []
    for p in pairs:
        m = p["margin"]
        if math.isnan(m):
            continue
        v = max(-2.0, min(2.0, m))
        up_id = p["upstream"].split(":", 1)[1]
        label = (
            f"{m:+.2f} s vs {up_id}"
            if math.isfinite(m)
            else (f"{up_id} does not operate" if m > 0 else f"{up_id} operates first; this device does not")
        )
        values.append({"id": p["downstream"], "value": round(v, 3), "label": label})
    marks = [
        marker(
            feeder,
            p["downstream"],
            "failing_device",
            f"{p['downstream'].split(':', 1)[1]} vs {p['upstream'].split(':', 1)[1]}: {p['margin']:+.2f} s",
        )
        for p in bad[:100]
    ]
    charts = [_chart(model, p, curves, cfg) for p in ordered[: int(cfg["chart_pairs"])]]

    worst = ordered[0] if ordered and not math.isnan(ordered[0]["margin"]) else None
    after_bad = sum(1 for p in after if p and p["status"] == "miscoordinated")
    summary = {
        "devices": len(devs),
        "pairs": len(pairs),
        "miscoordinated": len(bad),
        "pairs_ok": sum(1 for p in pairs if p["status"] == "ok"),
        "worst_margin_s": _r(worst["margin"], 3) if worst else None,
        "worst_pair": f"{worst['downstream']} -> {worst['upstream']}" if worst else None,
        "slow_clearing": len(slow),
        "curves_assumed": sum(1 for dv in devs.values() if dv.assumed),
        "relays_to_regrade": len(suggested),
        "miscoordinated_after_grading": after_bad,
        "max_dial_suggested": max((s["dial_suggested"] for s in suggested), default=None),
    }
    for p in pairs:
        p["margin_s"] = _r(p.pop("margin"), 4)
    return {
        "summary": summary,
        "violations": findings,
        "details": {
            "pairs": sorted(pairs, key=lambda p: (p["margin_s"] is None, p["margin_s"] or 0)),
            "devices": dev_rows,
            "suggested_settings": suggested,
            "curves": charts,
            "criteria": {
                k: cfg[k]
                for k in ("cti_relay_relay_s", "cti_fuse_relay_s", "fuse_fuse_ratio", "max_clearing_s", "max_multiple")
            },
        },
        "table": {"title": "Protection pairs (worst first)", "columns": TABLE_COLUMNS, "rows": rows},
        "recommendations": [],
        "overlays": {"coordination": {"values": values, "markers": [m for m in marks if m]}},
        "primary": "coordination",
        "level": 1.0,
    }


def _chart(model: ProtModel, p: dict[str, Any], curves: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """Curve points of one pair for a TCC chart (log-log), currents referred to the downstream device's voltage."""
    down, up = model.devices[p["downstream"]], model.devices[p["upstream"]]
    k = _ratio(down, up)
    n = int(cfg["curve_points"])
    lo = 0.9 * min(_pickup_of(curves[down.uid]), _pickup_of(curves[up.uid]) / k)
    hi = max(1.5 * p["i_max_a"], lo * 10)
    series = []
    for dv, scale in ((down, 1.0), (up, k)):
        c = curves[dv.uid]

        def at(fn: Any, s: float = scale) -> Any:
            return lambda amps: fn(amps * s)

        if isinstance(c, FuseLink):
            series.append(
                {
                    "device": dv.uid,
                    "label": f"{c.label} minimum melt",
                    "kind": "min_melt",
                    "points": points(at(c.min_melt), lo, hi, n),
                }
            )
            series.append(
                {
                    "device": dv.uid,
                    "label": f"{c.label} total clearing",
                    "kind": "total_clear",
                    "points": points(at(c.total_clear), lo, hi, n),
                }
            )
        else:
            if dv.fast is not None:
                series.append(
                    {
                        "device": dv.uid,
                        "label": dv.fast.label,
                        "kind": "fast",
                        "points": points(at(dv.fast.time), lo, hi, n),
                    }
                )
            series.append(
                {"device": dv.uid, "label": c.label, "kind": "operate", "points": points(at(c.relay_time), lo, hi, n)}
            )
    return {
        "downstream": down.uid,
        "upstream": up.uid,
        "base_kv_ll": round(down.kv_ln * SQRT3, 3),
        "i_max_a": p["i_max_a"],
        "i_min_a": p["i_min_a"],
        "margin_s": _r(p["margin"], 4) if not math.isnan(p["margin"]) else None,
        "status": p["status"],
        "axes": {"x": "current (A, log)", "y": "time (s, log)"},
        "series": series,
    }


def _pickup_of(c: Any) -> float:
    return float(c.pickup_a)
