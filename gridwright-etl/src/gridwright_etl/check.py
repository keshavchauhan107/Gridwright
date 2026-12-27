"""What is checked after every import, whatever the source: consistency, coverage and the rule book."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass

from gridwright.domain.enums import DeviceType, EquipmentType, NetworkMode
from gridwright.formats.nahb import NahbDocument
from gridwright.importers.report import ImportReport, IssueSeverity
from gridwright.knowledge.profile import build_design_profile
from gridwright.rules.base import RuleContext
from gridwright.rules.engine import validate
from gridwright.services.container import params_from_profile


def check_consistency(document: NahbDocument, report: ImportReport) -> None:
    """Errors (nothing may be loaded) for references that lead nowhere; a warning for nodes without a position."""
    h = document.hierarchy
    errors = [*h.integrity_errors(), *document.grid.reference_errors()]
    modes = {f.code: f.mode for f in h.feeders}
    for net in document.networks:
        errors += [f"{net.feeder_code}: {e}" for e in net.reference_errors()]
        if net.feeder_code not in modes:
            errors.append(f"{net.feeder_code}: the network has no feeder in the hierarchy")
        for node in net.nodes:
            if node.lonlat is None and modes.get(net.feeder_code) is NetworkMode.GEO:
                report.add(
                    "NODE_WITHOUT_POSITION",
                    IssueSeverity.WARNING,
                    "Node without a position: it is not on the map or in 3D",
                    f"{net.feeder_code}: {node.id}",
                )
    for e in errors:
        report.add("INTEGRITY", IssueSeverity.ERROR, "The imported model is not consistent", e)


@dataclass(frozen=True)
class Coverage:
    """How much of the network has one kind of data."""

    data: str
    present: int
    total: int
    needed_for: str

    @property
    def percent(self) -> float:
        return round(100 * self.present / self.total, 1) if self.total else 0.0


def coverage(document: NahbDocument) -> list[Coverage]:
    """What studies and 3D will find. A gap is no error: the study service then lists its own assumption."""
    out: list[Coverage] = []

    def add(data: str, present: Iterable[bool], needed_for: str) -> None:
        flags = list(present)
        out.append(Coverage(data, sum(flags), len(flags), needed_for))

    nets, grid, library = document.networks, document.grid, document.equipment
    lines, units = [], []
    for net in nets:
        for d in net.devices:
            kind = EquipmentType.for_device(d.type)
            item = library.get(kind, d.equipment_id) if kind and d.equipment_id else None
            if d.type in (DeviceType.CABLE, DeviceType.OVERHEAD_LINE):
                lines.append(item is not None and item.params.get("r1_ohm_per_km") is not None)
            elif d.type is DeviceType.TRANSFORMER:
                units.append(item is not None)
    curves = {p.owner for p in grid.load_profiles if p.owner_kind == "feeder"}
    add("Line impedance", lines, "power flow")
    add("Transformer datasheet", units, "power flow")
    add("Feeder with load", (any(ld.kva for ld in n.loads) for n in nets), "power flow")
    add(
        "Feeder with source impedance",
        (n.source is not None and n.source.impedance is not None for n in nets),
        "faults, protection, arc flash",
    )
    add("Feeder with a load curve", (n.feeder_code in curves for n in nets), "yearly energy, PV, storage")
    add("Node with position", (x.lonlat is not None for n in nets for x in n.nodes), "map, 3D")
    add("Node on a pole or structure", (x.structure_id is not None for n in nets for x in n.nodes), "3D")
    add("Structure height", (s.height_m is not None for s in grid.structures), "3D")
    add("Ground elevation", (s.ground_elevation_m is not None for s in grid.structures), "3D")
    return out


@dataclass(frozen=True)
class RuleSummary:
    """The rule book on every imported feeder."""

    feeders: int
    without_errors: int
    findings: dict[str, int]  # "LOAD-002 warning" -> count


def check_rules(document: NahbDocument) -> RuleSummary:
    """With the limits the app uses once it has learned this network's practice."""
    found: Counter[str] = Counter()
    passed = 0
    feeders = {f.code: f for f in document.hierarchy.feeders}
    params = params_from_profile(build_design_profile(document.networks, document.equipment))
    for net in document.networks:
        feeder = feeders[net.feeder_code]
        report = validate(
            RuleContext(
                net=net,
                library=document.equipment,
                feeder=feeder,
                params=params.model_copy(update={"nominal_kv": feeder.voltage_kv}),
            )
        )
        passed += report.passed
        found.update(f"{f.rule_id} {f.severity.value}" for f in report.findings)
    return RuleSummary(len(document.networks), passed, dict(sorted(found.items())))


def as_dict(report: ImportReport, covered: list[Coverage], rules: RuleSummary) -> dict[str, object]:
    """All three checks for the ``--report`` file."""
    return {
        "import": report.model_dump(mode="json"),
        "coverage": [{**asdict(c), "percent": c.percent} for c in covered],
        "rules": asdict(rules),
    }
