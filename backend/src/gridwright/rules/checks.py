"""Rule implementations (catalogue in prompt.md section 5). Importing this module registers them."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Iterator

from gridwright.domain.enums import DeviceType, EquipmentType, NetworkMode
from gridwright.domain.equipment import Equipment
from gridwright.domain.geometry import polyline_length_m
from gridwright.rules.base import (
    REGISTRY,
    Finding,
    Rule,
    RuleContext,
    Severity,
    capped,
    node_ref,
    rule,
    section_ref,
)

E, W, I = Severity.ERROR, Severity.WARNING, Severity.INFO  # noqa: E741
PROTECTIVE = (DeviceType.FUSE, DeviceType.BREAKER, DeviceType.RECLOSER, DeviceType.SECTIONALIZER)
MAX_LISTED = 25


def _r(rule_id: str) -> Rule:
    return REGISTRY[rule_id]


# =============================================================================== topology
@rule("TOPO-001")
def topo_001(ctx: RuleContext) -> Iterator[Finding]:
    net, r = ctx.net, _r("TOPO-001")
    node_ids = {n.id for n in net.nodes}
    if not net.head_node_id or net.head_node_id not in node_ids:
        yield r.finding(ctx, f"Head node {net.head_node_id!r} is missing from the network")
        return
    if net.source is None:
        yield r.finding(
            ctx,
            "Feeder has no source",
            [node_ref(net.head_node_id)],
            severity=W,
            suggestion="Attach the substation's source to the head node",
        )
    elif net.source.node_id != net.head_node_id:
        yield r.finding(
            ctx,
            f"Source sits on {net.source.node_id!r}, not on the head node",
            [node_ref(net.source.node_id)],
        )


@rule("TOPO-002")
def topo_002(ctx: RuleContext) -> Iterator[Finding]:
    comps = ctx.graph.components()
    if len(comps) <= 1:
        return
    head = ctx.net.head_node_id
    for comp in comps:
        if head in comp:
            continue
        nodes = sorted(comp)
        yield _r("TOPO-002").finding(
            ctx,
            f"{len(nodes)} node(s) are not connected to the feeder",
            [node_ref(n) for n in nodes[:MAX_LISTED]],
            suggestion="Connect the island with a section or remove it",
        )


@rule("TOPO-003")
def topo_003(ctx: RuleContext) -> Iterator[Finding]:
    for sid in ctx.graph.loop_sections:
        yield _r("TOPO-003").finding(
            ctx,
            f"Section {sid} closes a loop in the normal (closed) state",
            [section_ref(sid)],
            suggestion="Open a switch on the loop to make the feeder radial",
        )


@rule("TOPO-004")
def topo_004(ctx: RuleContext) -> Iterator[Finding]:
    for problem in ctx.net.reference_errors()[:MAX_LISTED]:
        yield _r("TOPO-004").finding(ctx, problem)


@rule("TOPO-005")
def topo_005(ctx: RuleContext) -> Iterator[Finding]:
    g = ctx.graph
    shared = set().union(*ctx.other_feeder_nodes.values()) if ctx.other_feeder_nodes else set()
    terminal = {
        DeviceType.TRANSFORMER,
        DeviceType.SPOT_LOAD,
        DeviceType.SHUNT_CAPACITOR,
        DeviceType.PV,
        DeviceType.BESS,
        DeviceType.GENERATOR,
    }
    count = 0
    for leaf in g.leaves():
        if leaf in shared or len(g.adjacency.get(leaf, [])) > 1:
            continue
        sid = g.parent[leaf].section_id
        if any(d.type in terminal for d in g.devices(sid)):
            continue
        count += 1
        if count <= MAX_LISTED:
            yield _r("TOPO-005").finding(
                ctx,
                f"Section {sid} ends at {leaf} without a terminal device",
                [section_ref(sid), node_ref(leaf)],
            )


@rule("TOPO-006")
def topo_006(ctx: RuleContext) -> Iterator[Finding]:
    g = ctx.graph
    dead = [
        d
        for d in ctx.net.devices
        if d.type in (DeviceType.TRANSFORMER, DeviceType.SPOT_LOAD)
        and d.section_id in g.sections
        and g.section_edge(d.section_id) is None
        and d.section_id not in g.loop_sections
    ]
    if dead:
        yield _r("TOPO-006").finding(
            ctx,
            f"{len(dead)} transformer(s)/load(s) are not energised in the normal state",
            [d.uid for d in dead[:MAX_LISTED]],
            suggestion="Check open points and connectivity",
        )


@rule("TIE-001")
def tie_001(ctx: RuleContext) -> Iterator[Finding]:
    if not ctx.other_feeder_nodes:
        return
    g = ctx.graph
    shared = set().union(*ctx.other_feeder_nodes.values())
    for sid in sorted(g.open_sections):
        s = g.sections[sid]
        ends = {s.from_node, s.to_node}
        if any(d.attributes.get("tie_to") for d in g.devices(sid)):
            continue  # the other feeder is known, only not in this workspace
        far = [n for n in ends if n not in g.energised_nodes] or list(ends)
        if any(n in shared for n in ends):
            continue
        if all(len(g.adjacency.get(n, [])) <= 1 for n in far):
            yield _r("TIE-001").finding(
                ctx, f"Open point on section {sid} does not lead to another feeder", [section_ref(sid)]
            )


# =============================================================================== phase / voltage
@rule("PH-001")
def ph_001(ctx: RuleContext) -> Iterator[Finding]:
    g = ctx.graph
    for node in g.order:
        edge = g.parent.get(node)
        if edge is None:
            continue
        up = g.parent.get(edge.upstream)
        if up is None:
            continue
        child, parent = g.sections[edge.section_id], g.sections[up.section_id]
        if not child.phase.issubset(parent.phase):
            yield _r("PH-001").finding(
                ctx,
                f"Section {child.id} ({child.phase.value}) is fed by {parent.id} ({parent.phase.value})",
                [section_ref(child.id), section_ref(parent.id)],
                fix=[{"op": "update_section", "id": child.id, "phase": parent.phase.value}]
                if parent.phase.size == 1
                else None,
            )


@rule("PH-002")
def ph_002(ctx: RuleContext) -> Iterator[Finding]:
    per_phase: dict[str, float] = {"A": 0.0, "B": 0.0, "C": 0.0}
    count = 0
    for d in ctx.net.devices_of_type(DeviceType.TRANSFORMER):
        eq = ctx.equipment(d)
        section = ctx.graph.sections.get(d.section_id)
        if eq is None or section is None or section.phase.size != 1 or not eq.rated_kva:
            continue
        per_phase[section.phase.value] += eq.rated_kva
        count += 1
    if count < 3:
        return
    mean = sum(per_phase.values()) / 3
    spread = (max(per_phase.values()) - min(per_phase.values())) / mean * 100 if mean else 0
    if spread > ctx.params.phase_imbalance_pct:
        detail = ", ".join(f"{p}={v:.0f} kVA" for p, v in sorted(per_phase.items()))
        yield _r("PH-002").finding(
            ctx,
            f"Single-phase DT kVA imbalance {spread:.0f} % ({detail})",
            suggestion="Move taps to the lightly loaded phase",
        )


def _expected_kv(ctx: RuleContext, phases: int) -> tuple[float, ...]:
    ll = ctx.params.nominal_kv
    return (ll / math.sqrt(3), ll) if phases == 1 else (ll,)


def _kv_matches(kv: float, expected: tuple[float, ...]) -> bool:
    return any(abs(kv - e) / e <= 0.1 for e in expected)


@rule("VOLT-001")
def volt_001(ctx: RuleContext) -> Iterator[Finding]:
    minimum = ctx.params.nominal_kv / math.sqrt(3) * 0.9
    for d in ctx.net.devices:
        if not d.type.is_conductor:
            continue
        eq = ctx.equipment(d)
        if eq is None or eq.is_placeholder or not eq.rated_kv:
            continue
        if eq.rated_kv < minimum:
            yield _r("VOLT-001").finding(
                ctx,
                f"{eq.id} is rated {eq.rated_kv} kV, below the {ctx.params.nominal_kv} kV feeder's "
                f"phase voltage",
                [d.uid],
            )


@rule("VOLT-002")
def volt_002(ctx: RuleContext) -> Iterator[Finding]:
    for d in ctx.net.devices_of_type(DeviceType.TRANSFORMER):
        eq, section = ctx.equipment(d), ctx.graph.sections.get(d.section_id)
        if eq is None or section is None or eq.is_placeholder:
            continue
        if eq.phases == 3 and section.phase.size < 3:
            yield _r("VOLT-002").finding(
                ctx, f"Three-phase {eq.id} on {section.phase.value} section {section.id}", [d.uid]
            )
            continue
        kv = eq.params.get("primary_kv")
        if (
            isinstance(kv, int | float)
            and kv > 0
            and not _kv_matches(float(kv), _expected_kv(ctx, eq.phases or 3))
        ):
            yield _r("VOLT-002").finding(
                ctx, f"{eq.id} primary {kv} kV does not match the {ctx.params.nominal_kv} kV feeder", [d.uid]
            )


# =============================================================================== protection
@rule("PROT-001")
def prot_001(ctx: RuleContext) -> Iterator[Finding]:
    g = ctx.graph
    head = ctx.net.head_node_id
    first = [e.section_id for e in g.children.get(head, [])]
    second = [e.section_id for s in first for e in g.children.get(g.section_edge(s).downstream, [])]  # type: ignore[union-attr]
    if not any(g.devices(s, DeviceType.BREAKER, DeviceType.RECLOSER) for s in first + second):
        yield _r("PROT-001").finding(
            ctx,
            "No breaker found at the start of the feeder",
            [section_ref(s) for s in first],
            suggestion="Add a feeder breaker on the first section",
        )


def _fl_current(eq: Equipment | None) -> float:
    return (eq.primary_full_load_current_a() or 0.0) if eq else 0.0


@rule("PROT-002")
def prot_002(ctx: RuleContext) -> Iterator[Finding]:
    g = ctx.graph
    dts_below = _transformers_below(ctx)
    limit = ctx.params.max_dts_per_protective_device
    missing = []
    for d in ctx.net.devices_of_type(DeviceType.TRANSFORMER):
        edge = g.section_edge(d.section_id)
        if edge is None:
            continue
        chain = [d.section_id, *g.path_to_source(edge.upstream)]
        nearest = next((sid for sid in chain if g.devices(sid, *PROTECTIVE)), None)
        if nearest is None or dts_below.get(nearest, 0) > limit:
            missing.append(d)
    for d in missing[:MAX_LISTED]:
        yield _r("PROT-002").finding(
            ctx,
            f"Transformer {d.id} has no dedicated protection",
            [d.uid],
            suggestion="Add a fuse at the from-end of the transformer section",
        )
    if len(missing) > MAX_LISTED:
        yield _r("PROT-002").finding(
            ctx, f"... and {len(missing) - MAX_LISTED} more unprotected transformers"
        )


def _transformers_below(ctx: RuleContext) -> dict[str, int]:
    """Number of transformers on or below each energised section."""
    g = ctx.graph
    at_node: dict[str, int] = {}
    for node in reversed(g.order):
        edge = g.parent.get(node)
        own = len(g.devices(edge.section_id, DeviceType.TRANSFORMER)) if edge else 0
        at_node[node] = own + sum(at_node[e.downstream] for e in g.children.get(node, []))
    return {edge.section_id: at_node[node] for node, edge in g.parent.items()}


def _best_fuse(ctx: RuleContext, fl_current: float, rated_kv: float | None) -> Equipment | None:
    target_min, target = fl_current * ctx.params.fuse_ratio_min, fl_current * 2.0
    candidates = [
        f
        for f in ctx.library.of_type(EquipmentType.FUSE)
        if f.rated_current_a
        and f.rated_current_a >= target_min
        and not f.is_placeholder
        and (rated_kv is None or (f.rated_kv or 0) >= rated_kv * 0.9)
        and f.rated_current_a <= fl_current * ctx.params.fuse_ratio_max
    ]
    return min(candidates, key=lambda f: abs((f.rated_current_a or 0) - target), default=None)


@rule("PROT-003")
def prot_003(ctx: RuleContext) -> Iterator[Finding]:
    yield from capped(ctx, _r("PROT-003"), _prot_003(ctx), MAX_LISTED)


def _prot_003(ctx: RuleContext) -> Iterator[Finding]:
    g = ctx.graph
    for fuse in ctx.net.devices_of_type(DeviceType.FUSE):
        feq = ctx.equipment(fuse)
        if feq is None or not feq.rated_current_a or g.section_edge(fuse.section_id) is None:
            continue
        dts = [
            d
            for sid in g.downstream_sections(fuse.section_id)
            for d in g.devices(sid, DeviceType.TRANSFORMER)
        ]
        fl = sum(_fl_current(ctx.equipment(d)) for d in dts)
        if fl <= 0:
            continue
        ratio = feq.rated_current_a / fl
        if ctx.params.fuse_ratio_min <= ratio <= ctx.params.fuse_ratio_max:
            continue
        better = _best_fuse(ctx, fl, feq.rated_kv)
        yield _r("PROT-003").finding(
            ctx,
            f"Fuse {fuse.id} ({feq.id}) is {ratio:.1f}x the {fl:.1f} A full-load current of {len(dts)} transformer(s)",
            [fuse.uid, *(d.uid for d in dts[:5])],
            suggestion=f"Use {better.id}" if better else "No suitable fuse in the library",
            fix=[{"op": "update_device", "type": "fuse", "id": fuse.id, "equipment_id": better.id}]
            if better
            else None,
        )


@rule("PROT-004")
def prot_004(ctx: RuleContext) -> Iterator[Finding]:
    for d in ctx.net.devices:
        if not d.type.is_switching or d.is_open:
            continue
        eq = ctx.equipment(d)
        if eq is None or not eq.rated_current_a or d.type is DeviceType.FUSE:
            continue
        current = ctx.section_current_a(d.section_id)
        if current > eq.rated_current_a:
            yield _r("PROT-004").finding(
                ctx,
                f"{d.type.value} {d.id} ({eq.id}, {eq.rated_current_a:.0f} A) carries about {current:.0f} A",
                [d.uid],
            )


# =============================================================================== equipment
@rule("EQP-001")
def eqp_001(ctx: RuleContext) -> Iterator[Finding]:
    bad = []
    for d in ctx.net.devices:
        etype = EquipmentType.for_device(d.type)
        if etype is None:
            continue
        if not d.equipment_id or (etype, d.equipment_id) not in ctx.library:
            bad.append(d)
    for d in bad[:MAX_LISTED]:
        yield _r("EQP-001").finding(ctx, f"{d.uid} references unknown equipment {d.equipment_id!r}", [d.uid])


@rule("EQP-002")
def eqp_002(ctx: RuleContext) -> Iterator[Finding]:
    grouped: dict[str, list[str]] = defaultdict(list)
    for d in ctx.net.devices:
        eq = ctx.equipment(d)
        if eq is not None and eq.is_placeholder:
            grouped[f"{d.type.value}:{eq.id}"].append(d.uid)
    for key, uids in sorted(grouped.items()):
        yield _r("EQP-002").finding(ctx, f"{len(uids)} device(s) use placeholder {key}", uids[:MAX_LISTED])


# =============================================================================== loading
@rule("LOAD-001")
def load_001(ctx: RuleContext) -> Iterator[Finding]:
    flows = ctx.load_flow
    for d in ctx.net.devices:
        if not d.type.is_conductor:
            continue
        eq = ctx.equipment(d)
        if eq is None or not eq.rated_current_a or eq.is_placeholder:
            continue
        rating = eq.rated_current_a * float(d.attributes.get("parallel_cables") or 1)
        current = (
            flows.section_current_a(d.section_id)
            if flows is not None
            else ctx.section_current_a(d.section_id)
        )
        if current > rating:
            yield _r("LOAD-001").finding(
                ctx,
                f"Section {d.section_id}: {current:.0f} A exceeds {eq.id} rating {rating:.0f} A",
                [d.uid, section_ref(d.section_id)],
                suggestion="Use a larger conductor or split the feeder",
            )


@rule("LOAD-002")
def load_002(ctx: RuleContext) -> Iterator[Finding]:
    yield from capped(ctx, _r("LOAD-002"), _load_002(ctx), MAX_LISTED)


def _load_002(ctx: RuleContext) -> Iterator[Finding]:
    for d in ctx.net.devices_of_type(DeviceType.TRANSFORMER):
        eq = ctx.equipment(d)
        if eq is None or not eq.rated_kva:
            continue
        pct = ctx.section_kva(d.section_id) / eq.rated_kva * 100
        if pct > ctx.params.dt_loading_max_pct:
            yield _r("LOAD-002").finding(ctx, f"Transformer {d.id} is loaded to {pct:.0f} %", [d.uid])
        elif pct > ctx.params.dt_loading_warn_pct:
            yield _r("LOAD-002").finding(
                ctx, f"Transformer {d.id} is loaded to {pct:.0f} %", [d.uid], severity=I
            )


@rule("LOAD-003")
def load_003(ctx: RuleContext) -> Iterator[Finding]:
    installed = 0.0
    for d in ctx.net.devices_of_type(DeviceType.TRANSFORMER):
        eq = ctx.equipment(d)
        installed += (eq.rated_kva or 0.0) if eq else 0.0
    connected = ctx.node_kva.get(ctx.net.head_node_id, 0.0)
    if installed > ctx.params.max_installed_kva:
        yield _r("LOAD-003").finding(
            ctx, f"Installed DT capacity {installed:.0f} kVA exceeds {ctx.params.max_installed_kva:.0f} kVA"
        )
    if connected > ctx.params.max_firm_kva:
        yield _r("LOAD-003").finding(
            ctx,
            f"Connected load {connected:.0f} kVA exceeds the firm capacity {ctx.params.max_firm_kva:.0f} kVA",
        )


@rule("ENV-001")
def env_001(ctx: RuleContext) -> Iterator[Finding]:
    length = 0.0
    for d in ctx.net.devices:
        if d.type.is_conductor:
            eq = ctx.equipment(d)
            if eq is None or eq.phases != 1:
                length += d.length_m or 0.0
    dts = len(ctx.net.devices_of_type(DeviceType.TRANSFORMER))
    if length > ctx.params.max_conductor_length_3p_m:
        yield _r("ENV-001").finding(
            ctx,
            f"3-phase conductor length {length / 1000:.1f} km exceeds "
            f"{ctx.params.max_conductor_length_3p_m / 1000:.1f} km",
        )
    if dts > ctx.params.max_transformers:
        yield _r("ENV-001").finding(
            ctx, f"{dts} transformers exceed the limit of {ctx.params.max_transformers}"
        )


@rule("VD-001")
def vd_001(ctx: RuleContext) -> Iterator[Finding]:
    flows = ctx.load_flow
    if flows is None:
        return
    limit = 1 - ctx.params.max_voltage_drop_pct / 100
    low = sorted(((v, n) for n, v in flows.min_voltage_pu.items() if v < limit))
    if low:
        yield _r("VD-001").finding(
            ctx,
            f"{len(low)} node(s) below {limit:.3f} pu; lowest {low[0][0]:.3f} pu at {low[0][1]}",
            [node_ref(n) for _, n in low[:MAX_LISTED]],
            suggestion="Reinforce the trunk or transfer load",
        )


# =============================================================================== geo
@rule("GEO-001")
def geo_001(ctx: RuleContext) -> Iterator[Finding]:
    if ctx.mode is not NetworkMode.GEO:
        return
    missing = [n.id for n in ctx.net.nodes if n.lonlat is None]
    if missing:
        yield _r("GEO-001").finding(
            ctx, f"{len(missing)} node(s) have no coordinates", [node_ref(n) for n in missing[:MAX_LISTED]]
        )


@rule("GEO-002")
def geo_002(ctx: RuleContext) -> Iterator[Finding]:
    coords = {n.id: n.lonlat for n in ctx.net.nodes}
    p = ctx.params
    count = 0
    for d in ctx.net.devices:
        if not d.type.is_conductor or d.length_m is None:
            continue
        s = ctx.graph.sections.get(d.section_id)
        if s is None:
            continue
        a, b = coords.get(s.from_node), coords.get(s.to_node)
        if not (a and b):
            continue
        geometric = polyline_length_m([a, *s.vertices, b])
        tolerance = max(p.geo_length_tolerance_m, geometric * p.geo_length_tolerance_pct / 100)
        if abs(geometric - d.length_m) > tolerance:
            count += 1
            if count <= MAX_LISTED:
                yield _r("GEO-002").finding(
                    ctx,
                    f"{d.uid} length {d.length_m:.1f} m differs from drawn {geometric:.1f} m",
                    [d.uid],
                    fix=[
                        {
                            "op": "update_device",
                            "type": d.type.value,
                            "id": d.id,
                            "length_m": round(geometric, 2),
                        }
                    ],
                )


# =============================================================================== naming
@rule("NAME-001")
def name_001(ctx: RuleContext) -> Iterator[Finding]:
    if not re.match(ctx.params.feeder_code_pattern, ctx.net.feeder_code):
        yield _r("NAME-001").finding(
            ctx, f"Feeder code {ctx.net.feeder_code!r} does not follow the convention"
        )
    if ctx.feeder and ctx.feeder.name != ctx.feeder.name.upper():
        yield _r("NAME-001").finding(ctx, f"Feeder name {ctx.feeder.name!r} is not upper-case")
