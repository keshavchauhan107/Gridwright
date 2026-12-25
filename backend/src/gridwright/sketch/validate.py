"""Sketch rules SKETCH-001..006 (rule book scope ``sketch``; docs/sld-sketch-import.md, step 5).

They check the IR before it may become a network: open recognition issues, unconfirmed connections, missing
ratings, unclassified symbols, unintended islands and the source. Titles, severities and the enabled flag come
from the effective rule book (database), like every other rule. Element references use ``sketch:<IR id>``.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterator

from gridwright.rules.base import Finding, RuleParams, Severity
from gridwright.rules.rulebook import Rulebook, RuleDefinition, builtin_rulebook
from gridwright.sketch.catalogue import Catalogue
from gridwright.sketch.ir import AttrStatus, ConnStatus, SketchIR

LABELS = {
    "equipment_id": "library equipment",
    "length_m": "length",
    "kva": "load kVA",
    "kv": "voltage",
}


def _ref(element_id: str) -> str:
    return f"sketch:{element_id}"


def validate_sketch(
    ir: SketchIR,
    catalogue: Catalogue,
    *,
    feeder_code: str = "",
    rulebook: Rulebook | None = None,
    params: RuleParams | None = None,
) -> list[Finding]:
    book = rulebook or builtin_rulebook()
    params = book.effective_params(params or RuleParams())
    findings: list[Finding] = []
    checks = {
        "SKETCH-001": _open_issues,
        "SKETCH-002": _proposed,
        "SKETCH-003": _ratings,
        "SKETCH-004": _symbols,
        "SKETCH-005": _islands,
        "SKETCH-006": _source,
    }
    for rule_id, check in checks.items():
        d = book.get(rule_id)
        if d is None or not d.enabled:
            continue
        for severity, message, elements in check(ir, catalogue, params):
            findings.append(
                Finding(
                    rule_id=d.id,
                    severity=d.severity if severity is None else severity,
                    title=d.title,
                    message=message,
                    feeder_code=feeder_code,
                    element_ids=[_ref(e) for e in elements],
                )
            )
    return findings


Result = Iterator[tuple[Severity | None, str, list[str]]]  # None = the rule's (operator-set) severity


def _name(ir: SketchIR, equipment_id: str) -> str:
    eq = ir.equipment_by_id().get(equipment_id)
    return (eq.name or eq.id) if eq else equipment_id


def _open_issues(ir: SketchIR, catalogue: Catalogue, params: RuleParams) -> Result:
    for issue in ir.open_issues():
        if issue.severity == "error":
            yield None, issue.message, [issue.id, *issue.element_ids]
        elif issue.severity == "warning":
            yield Severity.WARNING, issue.message, [issue.id, *issue.element_ids]
    terminals = ir.terminals()
    for c in ir.connections:
        if c.status is ConnStatus.AMBIGUOUS:
            t = terminals.get(c.terminal_id)
            yield (
                None,
                f"Unclear whether {_name(ir, t.equipment_id) if t else c.terminal_id} connects to node {c.node_id}",
                [c.id],
            )


def _proposed(ir: SketchIR, catalogue: Catalogue, params: RuleParams) -> Result:
    terminals = ir.terminals()
    for c in ir.connections:
        if c.status is not ConnStatus.PROPOSED:
            continue
        t = terminals.get(c.terminal_id)
        who = _name(ir, t.equipment_id) if t else c.terminal_id
        why = "; ".join(c.evidence) or c.source
        text = f"Proposed connection of {who} to node {c.node_id} ({c.confidence:.0%}: {why})"
        if c.confidence < params.sketch_min_confidence:
            yield None, text + ": confirm or reject it", [c.id, c.node_id]
        else:
            yield Severity.WARNING, text, [c.id, c.node_id]


def _ratings(ir: SketchIR, catalogue: Catalogue, params: RuleParams) -> Result:
    for eq in ir.equipment:
        sym = catalogue.get(eq.symbol)
        if sym is None or not sym.modelled:
            continue
        for key in sym.required:
            attr = eq.attributes.get(key)
            label = LABELS.get(key, key)
            if attr is None or not attr.known:
                reason = f" ({attr.reason})" if attr is not None and attr.reason else ""
                yield None, f"{eq.name or eq.id}: {label} is missing{reason}", [eq.id]
            elif attr.status is AttrStatus.SUGGESTED:
                yield (
                    Severity.WARNING,
                    f"{eq.name or eq.id}: {label} {attr.value} is a suggestion ({attr.reason}); accept or change it",
                    [eq.id],
                )


def _symbols(ir: SketchIR, catalogue: Catalogue, params: RuleParams) -> Result:
    for eq in ir.equipment:
        if catalogue.get(eq.symbol) is None:
            yield None, f"{eq.name or eq.id}: the symbol type is unknown; choose one", [eq.id]


def _islands(ir: SketchIR, catalogue: Catalogue, params: RuleParams) -> Result:
    for eq_id in unreached(ir, catalogue):
        eq = ir.equipment_by_id()[eq_id]
        yield (
            None,
            (
                f"{eq.name or eq.id} is not connected to the source: connect it or mark it as intentionally "
                "disconnected"
            ),
            [eq.id],
        )


def unreached(ir: SketchIR, catalogue: Catalogue) -> list[str]:
    """Modelled equipment not connected to the source (and not marked intentionally disconnected)."""
    sources = [e for e in ir.equipment if (s := catalogue.get(e.symbol)) and s.platform == "source"]
    if not sources:
        return []
    active = ir.terminal_nodes()
    node_equipment: dict[str, set[str]] = defaultdict(set)
    equipment_nodes: dict[str, set[str]] = defaultdict(set)
    for t_id, conn in active.items():
        eq_id = t_id.rsplit(".T", 1)[0]
        node_equipment[conn.node_id].add(eq_id)
        equipment_nodes[eq_id].add(conn.node_id)
    reached = {e.id for e in sources}
    queue = deque(reached)
    seen_nodes: set[str] = set()
    while queue:
        eq_id = queue.popleft()
        for node in equipment_nodes.get(eq_id, ()):
            if node in seen_nodes:
                continue
            seen_nodes.add(node)
            for other in node_equipment[node]:
                if other not in reached:
                    reached.add(other)
                    queue.append(other)
    return [
        eq.id
        for eq in ir.equipment
        if (sym := catalogue.get(eq.symbol)) is not None
        and sym.modelled
        and eq.id not in reached
        and not eq.intended_isolated
    ]


def _source(ir: SketchIR, catalogue: Catalogue, params: RuleParams) -> Result:
    sources = [e for e in ir.equipment if (s := catalogue.get(e.symbol)) and s.platform == "source"]
    if not sources:
        yield None, "No source is drawn: mark the grid / substation symbol as the source", []
    elif len(sources) > 1:
        names = ", ".join(e.name or e.id for e in sources)
        yield (
            None,
            f"{len(sources)} sources are drawn ({names}); keep one, or split the sketch into feeders",
            [e.id for e in sources],
        )


def sketch_rules(book: Rulebook | None = None) -> list[RuleDefinition]:
    return (book or builtin_rulebook()).of_scope("sketch")
