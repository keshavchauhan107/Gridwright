"""The rule book: versioned metadata of every validation rule, separate from the rule logic.

``rulebook.yaml`` (next to this module) is the built-in source. With a database it is synchronised into the
``rule_definition`` table, where operators may disable a rule, change its severity or override its parameters;
validation then runs against that *effective* rule book (``gridwright.rules.repository``). The pattern follows
ENTSO-E's QoCDC rule catalogue and W3C SHACL: rules are data (id, severity, message, named thresholds), the
checking engine is code.
"""

from __future__ import annotations

import hashlib
import json
from functools import cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from gridwright.rules.base import RuleParams, Severity

RULEBOOK_FILE = Path(__file__).with_name("rulebook.yaml")
RuleScope = Literal["feeder", "hierarchy", "sketch"]


class Reference(BaseModel):
    """A citation: the standard or data set, the clause or rule within it, and where to read it."""

    model_config = ConfigDict(frozen=True)

    source: str
    title: str
    clause: str | None = None
    url: str | None = None


class ParameterInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    unit: str = ""
    description: str = ""


class RuleDefinition(BaseModel):
    """One rule as stored in the rule book. ``severity`` and ``enabled`` are the effective values."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(pattern=r"^[A-Z]+-\d{3}$")
    title: str
    category: str
    scope: RuleScope = "feeder"
    severity: Severity
    default_severity: Severity | None = Field(
        default=None, description="Severity in the built-in rule book (set when an operator changed it)"
    )
    enabled: bool = True
    statement: str
    rationale: str = ""
    evidence: str = ""
    references: tuple[Reference, ...] = ()
    cim_classes: tuple[str, ...] = ()
    equipment_types: tuple[str, ...] = ()
    parameters: tuple[str, ...] = Field(default=(), description="RuleParams fields the rule reads")
    param_overrides: dict[str, Any] = Field(default_factory=dict)
    revision: int = 1

    @property
    def customised(self) -> bool:
        return (
            not self.enabled
            or bool(self.param_overrides)
            or (self.default_severity is not None and self.default_severity != self.severity)
        )

    @property
    def cim_uris(self) -> list[str]:
        return [f"cim:{c}" for c in self.cim_classes]


class Rulebook(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    version: str
    title: str
    description: str = ""
    parameters: dict[str, ParameterInfo] = Field(default_factory=dict)
    rules: tuple[RuleDefinition, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Rulebook:
        ids = [r.id for r in self.rules]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate rule ids: {duplicates}")
        known = set(RuleParams.model_fields)
        for r in self.rules:
            unknown = (set(r.parameters) | set(r.param_overrides)) - known
            if unknown:
                raise ValueError(f"{r.id} uses unknown parameters {sorted(unknown)}")
        return self

    def get(self, rule_id: str) -> RuleDefinition | None:
        return next((r for r in self.rules if r.id == rule_id), None)

    def of_scope(self, scope: RuleScope) -> list[RuleDefinition]:
        return [r for r in self.rules if r.scope == scope]

    def effective_params(self, base: RuleParams) -> RuleParams:
        """``base`` (code defaults, learned profile, feeder voltage) with the operators' overrides applied."""
        overrides: dict[str, Any] = {}
        for r in self.rules:
            if r.enabled:
                overrides.update(r.param_overrides)
        return RuleParams.model_validate({**base.model_dump(), **overrides}) if overrides else base

    def content_hash(self) -> str:
        """Hash of the built-in content (not of operator overrides); changes when the YAML changes."""
        payload = self.model_dump(
            mode="json", exclude={"rules": {"__all__": {"param_overrides", "revision"}}}
        )
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def parse_rulebook(data: dict[str, Any]) -> Rulebook:
    """Build a rule book from its YAML structure, resolving reference keys against ``sources``."""
    sources: dict[str, dict[str, Any]] = data.get("sources", {})
    rules = []
    for raw in data.get("rules", []):
        refs = []
        for ref in raw.get("references", []):
            key = ref["source"]
            if key not in sources:
                raise ValueError(f"{raw['id']}: unknown source {key!r}")
            refs.append(
                Reference(
                    source=key,
                    title=sources[key]["title"],
                    clause=ref.get("clause"),
                    url=ref.get("url") or sources[key].get("url"),
                )
            )
        rules.append(RuleDefinition.model_validate({**raw, "references": refs}))
    return Rulebook(
        id=data["id"],
        version=str(data["version"]),
        title=data["title"],
        description=data.get("description", ""),
        parameters={k: ParameterInfo(**v) for k, v in data.get("parameters", {}).items()},
        rules=tuple(sorted(rules, key=lambda r: r.id)),
    )


@cache
def builtin_rulebook() -> Rulebook:
    return parse_rulebook(yaml.safe_load(RULEBOOK_FILE.read_text(encoding="utf-8")))
