"""The rule book: consistency with the code, effective overrides, synchronisation and the generated document."""

from __future__ import annotations

from pathlib import Path

import pytest

from gridwright.core.errors import ValidationFailedError
from gridwright.design.builder import BuildResult
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.rules.base import CHECKS, REGISTRY, RuleContext, RuleParams, Severity
from gridwright.rules.engine import catalogue, validate
from gridwright.rules.repository import InMemoryRulebookRepository, RulePatch, merge
from gridwright.rules.rulebook import Rulebook, builtin_rulebook, parse_rulebook
from gridwright.rules.rulebook_doc import BEGIN, END, render_catalogue, replace_catalogue

DOC = Path(__file__).resolve().parents[3] / "docs" / "rulebook.md"


def test_every_rule_has_code_and_every_check_a_rule() -> None:
    book = builtin_rulebook()
    feeder_rules = {r.id for r in book.of_scope("feeder")}
    assert feeder_rules == set(CHECKS) == set(REGISTRY)
    assert {r.id for r in book.of_scope("hierarchy")} == {"HIER-001"}


def test_rules_are_documented_and_cited() -> None:
    for r in builtin_rulebook().rules:
        assert r.statement and r.rationale, r.id
        assert r.references, r.id
        assert all(ref.title for ref in r.references), r.id
        assert set(r.parameters) <= set(RuleParams.model_fields), r.id


def test_parameters_are_described() -> None:
    book = builtin_rulebook()
    used = {p for r in book.rules for p in r.parameters}
    assert used <= set(book.parameters), sorted(used - set(book.parameters))


def test_unknown_source_and_parameter_are_rejected() -> None:
    rule = {"id": "XX-001", "title": "t", "category": "c", "severity": "error", "statement": "s"}
    with pytest.raises(ValueError, match="unknown source"):
        parse_rulebook(
            {"id": "b", "version": "1", "title": "t", "rules": [{**rule, "references": [{"source": "x"}]}]}
        )
    with pytest.raises(ValueError, match="unknown parameters"):
        parse_rulebook({"id": "b", "version": "1", "title": "t", "rules": [{**rule, "parameters": ["nope"]}]})


def _book_with(changes: dict[str, dict[str, object]]) -> Rulebook:
    """The built-in rule book with some rules changed, e.g. ``{"NAME-001": {"enabled": False}}``."""
    book = builtin_rulebook()
    rules = tuple(r.model_copy(update=changes[r.id]) if r.id in changes else r for r in book.rules)
    return book.model_copy(update={"rules": rules})


def test_disabled_rules_do_not_run_unless_requested(built: BuildResult, library: EquipmentLibrary) -> None:
    book = _book_with({"NAME-001": {"enabled": False}})
    ctx = RuleContext(net=built.network, library=library)
    assert "NAME-001" not in validate(ctx, rulebook=book).rules_run
    assert validate(RuleContext(net=built.network, library=library), ["NAME-001"], book).rules_run == [
        "NAME-001"
    ]


def test_operator_severity_and_parameters_apply(built: BuildResult, library: EquipmentLibrary) -> None:
    book = _book_with({"ENV-001": {"severity": Severity.ERROR, "param_overrides": {"max_transformers": 1}}})
    report = validate(RuleContext(net=built.network, library=library), ["ENV-001"], book)
    assert [(f.rule_id, f.severity) for f in report.findings] == [("ENV-001", Severity.ERROR)]
    assert report.rulebook_version == builtin_rulebook().version
    assert (
        catalogue(book)[[r.id for r in catalogue(book)].index("ENV-001")].parameters["max_transformers"] == 1
    )


async def test_sync_keeps_operator_settings() -> None:
    repo = InMemoryRulebookRepository()
    book = builtin_rulebook()
    assert len(await repo.sync(book)) == len(book.rules)
    await repo.update(
        "PROT-003", RulePatch(severity=Severity.ERROR, param_overrides={"fuse_ratio_max": 4}), "op"
    )
    await repo.update("NAME-001", RulePatch(enabled=False), "op")
    assert await repo.sync(book) == []  # nothing changed in the rule book

    # A new rule-book version changes texts and a default severity; operator settings survive.
    changed = _book_with(
        {
            "PROT-003": {"statement": "new statement", "severity": Severity.INFO},
            "TOPO-005": {"severity": Severity.ERROR},
        }
    )
    assert sorted(await repo.sync(changed)) == ["PROT-003", "TOPO-005"]
    stored = await repo.load()
    prot = stored.get("PROT-003")
    assert prot is not None and prot.statement == "new statement"
    assert prot.severity is Severity.ERROR and prot.default_severity is Severity.INFO  # customised: kept
    assert prot.param_overrides == {"fuse_ratio_max": 4} and prot.customised
    topo = stored.get("TOPO-005")
    assert topo is not None and topo.severity is Severity.ERROR  # not customised: follows the new default
    name = stored.get("NAME-001")
    assert name is not None and not name.enabled
    assert [c.actor for c in await repo.changes("PROT-003")] == ["op"]


async def test_patch_validation_and_reset() -> None:
    repo = InMemoryRulebookRepository()
    with pytest.raises(ValidationFailedError, match="has no parameters"):
        await repo.update("TOPO-001", RulePatch(param_overrides={"fuse_ratio_max": 2}), "op")
    await repo.update("PROT-003", RulePatch(enabled=False, param_overrides={"fuse_ratio_min": 1.2}), "op")
    reset = await repo.update("PROT-003", RulePatch(reset=True), "op")
    assert reset.enabled and reset.param_overrides == {} and not reset.customised
    assert reset.revision == 3


def test_merge_drops_overrides_for_removed_parameters() -> None:
    builtin = builtin_rulebook().get("PROT-003")
    assert builtin is not None
    stored = builtin.model_copy(
        update={"param_overrides": {"fuse_ratio_min": 1.2}, "default_severity": builtin.severity}
    )
    narrowed = builtin.model_copy(update={"parameters": ("fuse_ratio_max",)})
    merged, changed = merge(narrowed, stored)
    assert changed and merged.param_overrides == {} and merged.revision == stored.revision + 1


def test_document_catalogue_is_up_to_date() -> None:
    """docs/rulebook.md embeds the generated catalogue; regenerate with `gridwright rulebook export`."""
    document = DOC.read_text(encoding="utf-8")
    assert BEGIN in document and END in document
    assert replace_catalogue(document, render_catalogue(builtin_rulebook())) == document


def test_catalogue_lists_every_rule() -> None:
    text = render_catalogue(builtin_rulebook())
    for r in builtin_rulebook().rules:
        assert f"#### {r.id} — {r.title}" in text
