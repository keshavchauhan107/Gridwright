"""Run rules against a feeder and collect a validation report.

Rule logic is registered by id (``@rule``); titles, severities, texts and parameters come from the rule book.
:func:`validate` runs the enabled rules of a rule book: the built-in one, or the effective one read from the
database, where operators can disable rules, change severities and override parameters.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, Field

from gridwright.core.logging import get_logger
from gridwright.domain.hierarchy import Hierarchy
from gridwright.rules import checks as _checks  # noqa: F401 - registers the rules
from gridwright.rules import cim as _cim  # noqa: F401 - registers the CIM conformance rules
from gridwright.rules import cim_practice as _cim_practice  # noqa: F401 - registers the CIM practice rules
from gridwright.rules.base import CHECKS, REGISTRY, Finding, Rule, RuleContext, RuleParams, Severity
from gridwright.rules.rulebook import Reference, Rulebook, RuleDefinition, builtin_rulebook

log = get_logger(__name__)


def _bind(book: Rulebook) -> None:
    """Pair every implementation with its built-in definition (fails fast on drift)."""
    feeder_rules = {r.id: r for r in book.of_scope("feeder")}
    missing, orphans = sorted(set(feeder_rules) - set(CHECKS)), sorted(set(CHECKS) - set(feeder_rules))
    if missing or orphans:
        raise RuntimeError(
            f"rule book and implementations differ: no code for {missing}, no entry for {orphans}"
        )
    for rule_id, d in feeder_rules.items():
        REGISTRY[rule_id] = Rule(
            d.id, d.title, d.severity, d.category, d.statement, CHECKS[rule_id], tuple(d.cim_uris)
        )


_bind(builtin_rulebook())


class RuleInfo(BaseModel):
    id: str
    title: str
    severity: Severity
    category: str
    description: str
    references: list[str] = Field(default_factory=list, description="CIM classes, e.g. cim:Terminal")
    scope: str = "feeder"
    enabled: bool = True
    rationale: str = ""
    evidence: str = ""
    sources: list[Reference] = Field(default_factory=list, description="Standards and data the rule rests on")
    equipment_types: list[str] = Field(default_factory=list)
    parameters: dict[str, Any] = Field(default_factory=dict, description="Effective parameter values")
    customised: bool = False


class ValidationReport(BaseModel):
    feeder_code: str
    findings: list[Finding] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)
    rules_run: list[str] = Field(default_factory=list)
    rulebook_version: str = ""

    @property
    def passed(self) -> bool:
        return self.counts.get("error", 0) == 0

    def summary(self) -> dict[str, object]:
        by_rule = Counter(f.rule_id for f in self.findings)
        return {
            "feeder": self.feeder_code,
            "passed": self.passed,
            "counts": self.counts,
            "by_rule": dict(sorted(by_rule.items())),
            "rulebook_version": self.rulebook_version,
        }


def rule_info(d: RuleDefinition, params: dict[str, Any]) -> RuleInfo:
    return RuleInfo(
        id=d.id,
        title=d.title,
        severity=d.severity,
        category=d.category,
        description=d.statement,
        references=d.cim_uris,
        scope=d.scope,
        enabled=d.enabled,
        rationale=d.rationale,
        evidence=d.evidence,
        sources=list(d.references),
        equipment_types=list(d.equipment_types),
        parameters={p: params.get(p) for p in d.parameters},
        customised=d.customised,
    )


def catalogue(book: Rulebook | None = None, base_params: RuleParams | None = None) -> list[RuleInfo]:
    """The rules of a rule book with their effective parameter values."""
    book = book or builtin_rulebook()
    params = book.effective_params(base_params or RuleParams()).model_dump(mode="json")
    return [rule_info(d, params) for d in book.rules]


def _select(book: Rulebook, rule_ids: Iterable[str] | None) -> list[RuleDefinition]:
    if rule_ids is not None:  # explicitly requested rules run even when disabled
        wanted = set(rule_ids)
        return [d for d in book.of_scope("feeder") if d.id in wanted and d.id in REGISTRY]
    return [d for d in book.of_scope("feeder") if d.enabled and d.id in REGISTRY]


def validate(
    ctx: RuleContext, rule_ids: Iterable[str] | None = None, rulebook: Rulebook | None = None
) -> ValidationReport:
    book = rulebook or builtin_rulebook()
    ctx.params = book.effective_params(ctx.params)
    findings: list[Finding] = []
    selected = _select(book, rule_ids)
    for d in selected:
        r = REGISTRY[d.id]
        try:
            produced = list(r.check(ctx))
        except Exception as exc:  # a broken rule must not hide the others
            log.exception("rule failed", rule=r.id, feeder=ctx.net.feeder_code)
            findings.append(
                Finding(
                    rule_id=r.id,
                    severity=Severity.WARNING,
                    title=d.title,
                    message=f"Rule could not be evaluated: {exc}",
                    feeder_code=ctx.net.feeder_code,
                )
            )
            continue
        for f in produced:
            # The operator's severity replaces the rule's default; graded findings (e.g. info) keep theirs.
            if f.severity == r.severity and d.severity != r.severity:
                f = f.model_copy(update={"severity": d.severity})
            findings.append(f.model_copy(update={"title": d.title}) if d.title != f.title else f)
    counts = Counter(f.severity.value for f in findings)
    return ValidationReport(
        feeder_code=ctx.net.feeder_code,
        findings=findings,
        counts={s.value: counts.get(s.value, 0) for s in Severity},
        rules_run=[d.id for d in selected],
        rulebook_version=book.version,
    )


def validate_hierarchy(h: Hierarchy, rulebook: Rulebook | None = None) -> list[Finding]:
    """HIER-001: parent references and duplicate codes."""
    d = (rulebook or builtin_rulebook()).get("HIER-001")
    if d is None or not d.enabled:
        return []
    return [
        Finding(rule_id=d.id, severity=d.severity, title=d.title, message=m, feeder_code="")
        for m in h.integrity_errors()
    ]
