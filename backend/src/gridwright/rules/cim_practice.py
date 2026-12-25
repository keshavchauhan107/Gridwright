"""Rules derived from the CIM reference feeders (``training data/CIM``) and published distribution practice.

Statements, evidence and references are in the rule book (``rulebook.yaml``). Attribute conventions the rules
read (set by the builder, the editors and the CIM importer):

* transformer equipment ``params``: ``secondary_kv``, ``vector_group``, ``hv_connection``, ``lv_connection``
* line and cable equipment ``params``: ``r1_ohm_per_km``, ``x1_ohm_per_km``, ``r0_ohm_per_km``, ``x0_ohm_per_km``
* shunt-capacitor device ``attributes``: ``control_mode``, ``v_on_pu``, ``v_off_pu``, ``kvar``
* spot-load device ``attributes``: ``der`` - a list of ``{"id", "type", "kva", "phase"}``
* ``pv`` / ``bess`` / ``generator`` device ``attributes``: ``kw``, ``kva``, ``pf``, ``kwh``, ... (gridwright.domain.der)
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Iterator
from typing import Any

from gridwright.domain.der import der_kva, rating_problems
from gridwright.domain.enums import DeviceLocation, DeviceType
from gridwright.domain.equipment import Equipment
from gridwright.domain.network import Device
from gridwright.rules.base import REGISTRY, Finding, Rule, RuleContext, node_ref, rule

MAX_LISTED = 25
INTERRUPTERS = (DeviceType.BREAKER, DeviceType.RECLOSER, DeviceType.SECTIONALIZER)
_ORDER = {DeviceLocation.FROM: 0, DeviceLocation.BODY: 1, DeviceLocation.TO: 2}
_VECTOR_GROUP = re.compile(r"^(YN|Y|D|Z)(yn|y|d|z)?(\d{1,2})?$")


def _r(rule_id: str) -> Rule:
    return REGISTRY[rule_id]


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _upstream_devices(ctx: RuleContext, device: Device, types: tuple[DeviceType, ...]) -> list[Device]:
    """Devices of ``types`` between ``device`` and the source, nearest first."""
    g = ctx.graph
    edge = g.section_edge(device.section_id)
    if edge is None:
        return []
    here = [
        d
        for d in g.devices(device.section_id, *types)
        if d is not device and _ORDER[d.location] < _ORDER[device.location]
    ]
    here.sort(key=lambda d: _ORDER[d.location], reverse=True)
    return here + [d for sid in g.path_to_source(edge.upstream) for d in reversed(g.devices(sid, *types))]


# =============================================================================== topology
@rule("TOPO-007")
def topo_007(ctx: RuleContext) -> Iterator[Finding]:
    g = ctx.graph
    wrong: list[Device] = []
    for s in ctx.net.sections:
        edge = g.section_edge(s.id)
        if edge is None:
            continue
        for d in g.devices(s.id):
            if d.location is DeviceLocation.BODY or d.type is DeviceType.SPOT_LOAD:
                continue
            feeding = d.normal_feeding_node or s.from_node  # CYME stores the side per device
            if feeding != edge.upstream:
                wrong.append(d)
    if wrong:
        listed = ", ".join(d.uid for d in wrong[:5]) + (
            f" and {len(wrong) - 5} more" if len(wrong) > 5 else ""
        )
        yield _r("TOPO-007").finding(
            ctx,
            f"{len(wrong)} end-located device(s) are fed from their load side: {listed}",
            [d.uid for d in wrong[:MAX_LISTED]],
            suggestion="Redraw the section from the source side or set the device's normal feeding node",
        )


def _is_distribution_transformer(ctx: RuleContext, eq: Equipment | None) -> bool:
    secondary = _number(eq.params.get("secondary_kv")) if eq else None
    return secondary is None or secondary <= ctx.params.lv_max_kv


@rule("TOPO-008")
def topo_008(ctx: RuleContext) -> Iterator[Finding]:
    g = ctx.graph
    for t in ctx.net.devices_of_type(DeviceType.TRANSFORMER):
        if g.section_edge(t.section_id) is None or not _is_distribution_transformer(ctx, ctx.equipment(t)):
            continue
        beyond = [
            d
            for sid in g.downstream_sections(t.section_id)[1:]
            for d in g.devices(sid)
            if d.type is not DeviceType.SPOT_LOAD
            and not d.type.is_der  # LV customers and LV DER belong there
        ]
        if beyond:
            kinds = sorted({d.type.value.replace("_", " ") for d in beyond})
            yield _r("TOPO-008").finding(
                ctx,
                f"{len(beyond)} medium-voltage device(s) ({', '.join(kinds)}) are fed from the secondary of "
                f"transformer {t.id}",
                [t.uid, *(d.uid for d in beyond[:MAX_LISTED])],
                suggestion="Move the transformer to the end of the branch or connect the equipment upstream of it",
            )


# =============================================================================== protection
@rule("PROT-005")
def prot_005(ctx: RuleContext) -> Iterator[Finding]:
    for d in ctx.net.devices:
        if d.type not in INTERRUPTERS:
            continue
        fuses = _upstream_devices(ctx, d, (DeviceType.FUSE,))
        if fuses:
            yield _r("PROT-005").finding(
                ctx,
                f"{d.type.value} {d.id} is downstream of fuse {fuses[0].id}",
                [d.uid, fuses[0].uid],
                suggestion="Place fuses on the laterals below the recloser, or replace the fuse with a recloser",
            )


@rule("PROT-006")
def prot_006(ctx: RuleContext) -> Iterator[Finding]:
    ratio_min = ctx.params.fuse_series_ratio_min
    count = 0
    for d in ctx.net.devices_of_type(DeviceType.FUSE):
        eq = ctx.equipment(d)
        rating = eq.rated_current_a if eq and not eq.is_placeholder else None
        if not rating:
            continue
        upstream = next(iter(_upstream_devices(ctx, d, (DeviceType.FUSE,))), None)
        up_eq = ctx.equipment(upstream) if upstream else None
        if upstream is None or up_eq is None or not up_eq.rated_current_a or up_eq.is_placeholder:
            continue
        if up_eq.rated_current_a < rating * ratio_min:
            count += 1
            if count <= MAX_LISTED:
                yield _r("PROT-006").finding(
                    ctx,
                    f"Fuse {d.id} ({rating:g} A) is larger than fuse {upstream.id} ({up_eq.rated_current_a:g} A) "
                    "upstream of it",
                    [d.uid, upstream.uid],
                )
    if count > MAX_LISTED:
        yield _r("PROT-006").finding(ctx, f"... and {count - MAX_LISTED} more fuse pairs out of order")


# =============================================================================== equipment
def _used_equipment(ctx: RuleContext, *types: DeviceType) -> dict[str, tuple[Equipment, list[Device]]]:
    used: dict[str, tuple[Equipment, list[Device]]] = {}
    for d in ctx.net.devices:
        if d.type in types and (eq := ctx.equipment(d)) is not None and not eq.is_placeholder:
            used.setdefault(eq.id, (eq, []))[1].append(d)
    return used


@rule("EQP-003")
def eqp_003(ctx: RuleContext) -> Iterator[Finding]:
    standard = ctx.params.standard_transformer_kva
    for eq_id, (eq, devices) in sorted(_used_equipment(ctx, DeviceType.TRANSFORMER).items()):
        if eq.rated_kva and not any(abs(eq.rated_kva - s) <= 0.5 for s in standard):
            yield _r("EQP-003").finding(
                ctx,
                f"{len(devices)} transformer(s) use {eq_id} rated {eq.rated_kva:g} kVA, not a preferred rating",
                [d.uid for d in devices[:MAX_LISTED]],
            )


@rule("EQP-004")
def eqp_004(ctx: RuleContext) -> Iterator[Finding]:
    p = ctx.params
    for eq_id, (eq, devices) in sorted(
        _used_equipment(ctx, DeviceType.CABLE, DeviceType.OVERHEAD_LINE).items()
    ):
        r1, x1 = _number(eq.params.get("r1_ohm_per_km")), _number(eq.params.get("x1_ohm_per_km"))
        r0 = _number(eq.params.get("r0_ohm_per_km"))
        problems = []
        if r1 is not None and r1 < p.line_r_min_ohm_per_km:
            problems.append(f"R1 {r1:g} ohm/km")
        if x1 is not None and x1 < p.line_x_min_ohm_per_km:
            problems.append(f"X1 {x1:g} ohm/km")
        if not problems and r1 is not None and r0 is not None and r0 < r1:
            problems.append(f"R0 {r0:g} below R1 {r1:g} ohm/km")
        if problems:
            yield _r("EQP-004").finding(
                ctx,
                f"{eq_id} has implausible impedance ({'; '.join(problems)}), used by {len(devices)} device(s)",
                [d.uid for d in devices[:MAX_LISTED]],
            )


# =============================================================================== compensation and DER
@rule("CAP-001")
def cap_001(ctx: RuleContext) -> Iterator[Finding]:
    lo, hi = ctx.params.capacitor_v_min_pu, ctx.params.capacitor_v_max_pu
    for d in ctx.net.devices_of_type(DeviceType.SHUNT_CAPACITOR):
        v_on, v_off = _number(d.attributes.get("v_on_pu")), _number(d.attributes.get("v_off_pu"))
        if v_on is None or v_off is None:
            continue
        if not v_on < v_off:
            message = f"switches on at {v_on:g} pu, not below its switch-off voltage {v_off:g} pu"
        elif v_on < lo or v_off > hi:
            message = f"thresholds {v_on:g}/{v_off:g} pu are outside {lo:g}-{hi:g} pu"
        else:
            continue
        yield _r("CAP-001").finding(ctx, f"Capacitor {d.id} {message}", [d.uid])


def _capacitor_kvar(ctx: RuleContext, d: Device) -> float:
    eq = ctx.equipment(d)
    value = _number(d.attributes.get("kvar")) or (_number(eq.params.get("kvar")) if eq else None)
    return value or 0.0


@rule("CAP-002")
def cap_002(ctx: RuleContext) -> Iterator[Finding]:
    capacitors = ctx.net.devices_of_type(DeviceType.SHUNT_CAPACITOR)
    installed = sum(_capacitor_kvar(ctx, d) for d in capacitors)
    if installed <= 0:
        return
    demand = ctx.params.demand_factor * sum(
        ld.kva * math.sqrt(max(0.0, 1 - (ld.power_factor_pct / 100) ** 2)) for ld in ctx.net.loads
    )
    if demand <= 0:
        return
    limit = demand * ctx.params.capacitor_max_reactive_ratio
    if installed > limit:
        yield _r("CAP-002").finding(
            ctx,
            f"{installed:.0f} kvar of capacitors exceed the {demand:.0f} kvar reactive demand of the feeder",
            [d.uid for d in capacitors[:MAX_LISTED]],
            suggestion="Remove or switch banks so that the feeder does not run leading at peak",
        )


def _der_kva(d: Device) -> float:
    entries = d.attributes.get("der") or []
    return sum(_number(e.get("kva")) or 0.0 for e in entries if isinstance(e, dict))


@rule("DER-001")
def der_001(ctx: RuleContext) -> Iterator[Finding]:
    g = ctx.graph
    der_at: defaultdict[str, float] = defaultdict(float)
    for d in ctx.net.devices_of_type(DeviceType.SPOT_LOAD):
        if (kva := _der_kva(d)) > 0:
            der_at[d.section_id] += kva
    for d in ctx.net.devices:
        if d.type.is_der and (kva := der_kva(d)) > 0:
            der_at[d.section_id] += kva
    if not der_at:
        return
    ratio_max = ctx.params.der_max_dt_ratio
    count = 0
    for t in ctx.net.devices_of_type(DeviceType.TRANSFORMER):
        eq = ctx.equipment(t)
        if eq is None or not eq.rated_kva:
            continue
        der = sum(der_at.get(sid, 0.0) for sid in g.downstream_sections(t.section_id))
        if der > eq.rated_kva * ratio_max:
            count += 1
            if count <= MAX_LISTED:
                edge = g.section_edge(t.section_id)
                yield _r("DER-001").finding(
                    ctx,
                    f"{der:g} kVA of DER behind transformer {t.id} ({eq.rated_kva:g} kVA) is "
                    f"{der / eq.rated_kva:.1f}x its rating",
                    [t.uid, *([node_ref(edge.downstream)] if edge else [])],
                    suggestion="Upgrade the transformer or limit the DER export",
                )
    if count > MAX_LISTED:
        yield _r("DER-001").finding(ctx, f"... and {count - MAX_LISTED} more transformers with excess DER")


@rule("DER-002")
def der_002(ctx: RuleContext) -> Iterator[Finding]:
    count = 0
    for d in ctx.net.devices:
        if not d.type.is_der or not (problems := rating_problems(d)):
            continue
        count += 1
        if count <= MAX_LISTED:
            yield _r("DER-002").finding(
                ctx,
                f"{d.type.value} {d.id}: " + "; ".join(problems),
                [d.uid],
                suggestion="Set the ratings in the device's attributes (kw, kva, pf; kwh for a battery)",
            )
    if count > MAX_LISTED:
        yield _r("DER-002").finding(ctx, f"... and {count - MAX_LISTED} more DER with incomplete ratings")


@rule("DER-003")
def der_003(ctx: RuleContext) -> Iterator[Finding]:
    g = ctx.graph
    dead = [
        d
        for d in ctx.net.devices
        if d.type.is_der
        and d.section_id in g.sections
        and g.section_edge(d.section_id) is None
        and d.section_id not in g.loop_sections
    ]
    if dead:
        yield _r("DER-003").finding(
            ctx,
            f"{len(dead)} PV, battery or generator device(s) are on a de-energised part of the feeder",
            [d.uid for d in dead[:MAX_LISTED]],
            suggestion="Connect the DER to an energised node or close the open point that isolates it",
        )


# =============================================================================== CIM: winding connections
def _winding(code: str) -> str:
    return "delta" if code.upper() == "D" else "zigzag" if code.upper() == "Z" else "wye"


def _connection(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    v = value.strip().upper()
    return (
        "delta"
        if v.startswith("D")
        else "zigzag"
        if v.startswith("Z")
        else "wye"
        if v.startswith("Y")
        else None
    )


@rule("CIM-010")
def cim_010(ctx: RuleContext) -> Iterator[Finding]:
    for eq_id, (eq, devices) in sorted(_used_equipment(ctx, DeviceType.TRANSFORMER).items()):
        group = eq.params.get("vector_group")
        if eq.phases == 1 or not isinstance(group, str) or not (m := _VECTOR_GROUP.match(group.strip())):
            continue
        hv, lv = _winding(m.group(1)), _winding(m.group(2)) if m.group(2) else None
        actual_hv, actual_lv = (
            _connection(eq.params.get("hv_connection")),
            _connection(eq.params.get("lv_connection")),
        )
        wrong = [
            f"{side} winding is {actual} but {group} says {expected}"
            for side, expected, actual in (("HV", hv, actual_hv), ("LV", lv, actual_lv))
            if expected and actual and expected != actual
        ]
        if wrong:
            yield _r("CIM-010").finding(
                ctx,
                f"{eq_id}: {'; '.join(wrong)} ({len(devices)} device(s))",
                [d.uid for d in devices[:MAX_LISTED]],
            )
