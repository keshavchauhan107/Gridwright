"""CIM conformance rules (category ``cim``).

These rules come from the IEC Common Information Model (IEC 61970-301 / IEC 61968-11), not from the
training data: the CYME samples show what is *typical*, CIM states what a network model must satisfy to be
*valid and exchangeable*. Each rule checks the CIM view of the feeder (``RuleContext.cim``) and names the
CIM classes it constrains, which links it to those classes in the knowledge graph.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator

from gridwright.cim.mapping import SHUNT_TYPES, CimObject
from gridwright.cim.ontology import is_a
from gridwright.domain.enums import DeviceType
from gridwright.rules.base import REGISTRY, Finding, Rule, RuleContext, Severity, rule, section_ref

E, W = Severity.ERROR, Severity.WARNING
MAX_LISTED = 25
SERIES_CLASSES = ("ACLineSegment", "PowerTransformer", "Switch")
SHUNT_CLASSES = (
    "EnergyConsumer",
    "EnergySource",
    "LinearShuntCompensator",
    "PowerElectronicsConnection",
    "SynchronousMachine",
)


def _r(rule_id: str) -> Rule:
    return REGISTRY[rule_id]


def _ref(o: CimObject) -> str:
    """Finding element reference of a CIM object (``fuse:FU-3``, ``node:N1``)."""
    source = o.source or o.mrid
    return source.removeprefix("device:")


def _summary(
    ctx: RuleContext, rule_id: str, bad: list[CimObject], what: str, **kwargs: object
) -> Iterator[Finding]:
    if not bad:
        return
    names = ", ".join(_ref(o) for o in bad[:5])
    more = f" and {len(bad) - 5} more" if len(bad) > 5 else ""
    yield _r(rule_id).finding(
        ctx,
        f"{len(bad)} {what}: {names}{more}",
        [_ref(o) for o in bad[:MAX_LISTED]],
        **kwargs,  # type: ignore[arg-type]
    )


@rule("CIM-001")
def cim_001(ctx: RuleContext) -> Iterator[Finding]:
    terminals = ctx.cim.terminals_of()
    bad: list[CimObject] = []
    for o in ctx.cim.objects:
        own = terminals.get(o.mrid, [])
        if any(is_a(o.cls, c) for c in SERIES_CLASSES):
            nodes = {t.refs.get("ConnectivityNode") for t in own}
            if len(own) != 2 or len(nodes) != 2:
                bad.append(o)
        elif o.cls in SHUNT_CLASSES and len(own) != 1:
            bad.append(o)
    yield from _summary(
        ctx,
        "CIM-001",
        bad,
        "equipment with both terminals on one node",
        suggestion="Connect the section's from and to ends to different nodes",
    )


@rule("CIM-002")
def cim_002(ctx: RuleContext) -> Iterator[Finding]:
    used = {t.refs.get("ConnectivityNode") for t in ctx.cim.of_class("Terminal")}
    bad = [n for n in ctx.cim.of_class("ConnectivityNode") if n.mrid not in used]
    yield from _summary(ctx, "CIM-002", bad, "nodes without connected equipment")


@rule("CIM-003")
def cim_003(ctx: RuleContext) -> Iterator[Finding]:
    bad = [o for o in ctx.cim.of_class("ACLineSegment") if not (o.attributes.get("length") or 0) > 0]
    yield from _summary(ctx, "CIM-003", bad, "line segments without a positive length")


@rule("CIM-004")
def cim_004(ctx: RuleContext) -> Iterator[Finding]:
    per_section = Counter(d.section_id for d in ctx.net.devices if d.type.is_conductor)
    for section_id, n in sorted(per_section.items()):
        if n > 1:
            yield _r("CIM-004").finding(
                ctx, f"Section {section_id} carries {n} conductors", [section_ref(section_id)]
            )


@rule("CIM-005")
def cim_005(ctx: RuleContext) -> Iterator[Finding]:
    infos = {o.mrid: o for o in ctx.cim.of_class("CableInfo", "OverheadWireInfo", "SwitchInfo")}
    bad = [
        o
        for o in ctx.cim.objects
        if (info := infos.get(str(o.refs.get("AssetDatasheet", "")))) is not None
        and not info.attributes.get("ratedCurrent")
        and not o.attributes.get("ratedCurrent")
    ]
    yield from _summary(ctx, "CIM-005", bad, "lines or switches whose datasheet has no rated current")


@rule("CIM-006")
def cim_006(ctx: RuleContext) -> Iterator[Finding]:
    ends: dict[str, dict[int, CimObject]] = defaultdict(dict)
    for end in ctx.cim.of_class("PowerTransformerEnd"):
        ends[str(end.refs["PowerTransformer"])][int(end.attributes["endNumber"])] = end
    bad: list[CimObject] = []
    for tr in ctx.cim.of_class("PowerTransformer"):
        e1, e2 = ends[tr.mrid].get(1), ends[tr.mrid].get(2)
        u1 = e1.attributes.get("ratedU") if e1 else None
        u2 = e2.attributes.get("ratedU") if e2 else None
        if not (isinstance(u1, int | float) and isinstance(u2, int | float) and e1 is not None):
            bad.append(tr)
        elif _ref(tr).startswith(f"{DeviceType.REGULATOR.value}:"):  # 1:1 autotransformer with a tap changer
            if not u1 >= u2 > 0:
                bad.append(tr)
        elif not (u1 > u2 > 0 and e1.attributes.get("ratedS")):
            bad.append(tr)
    yield from _summary(ctx, "CIM-006", bad, "transformers without two rated ends (ratedU, ratedS)")


@rule("CIM-007")
def cim_007(ctx: RuleContext) -> Iterator[Finding]:
    for d in ctx.net.devices:
        if d.is_open and not d.type.is_switching:
            yield _r("CIM-007").finding(
                ctx,
                f"{d.type.value.replace('_', ' ')} {d.id} is open; only switching devices can be open",
                [d.uid],
                fix=[{"op": "update_device", "type": d.type.value, "id": d.id, "state": "closed"}],
            )


@rule("CIM-008")
def cim_008(ctx: RuleContext) -> Iterator[Finding]:
    base = next(iter(ctx.cim.of_class("BaseVoltage")), None)
    if base is None:
        return
    kv = float(base.attributes["nominalVoltage"])
    for src in ctx.cim.of_class("EnergySource"):
        nominal = src.attributes.get("nominalVoltage")
        if isinstance(nominal, int | float) and abs(nominal - kv) > 0.01 * kv:
            yield _r("CIM-008").finding(
                ctx, f"Source {src.name} is {nominal:g} kV on a {kv:g} kV feeder", [_ref(src)]
            )


@rule("CIM-009")
def cim_009(ctx: RuleContext) -> Iterator[Finding]:
    sections = {s.id: s for s in ctx.net.sections}
    for d in ctx.net.devices:
        section = sections.get(d.section_id)
        if section is None or d.phase is None or d.type in SHUNT_TYPES or d.type is DeviceType.SPOT_LOAD:
            continue
        if not d.phase.issubset(section.phase):
            yield _r("CIM-009").finding(
                ctx,
                f"{d.uid} uses phases {d.phase.value} on {section.phase.value} section {section.id}",
                [d.uid, section_ref(section.id)],
            )
