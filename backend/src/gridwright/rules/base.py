"""Rule-engine primitives: findings, parameters, context and the rule registry."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cached_property
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from gridwright.domain.enums import DeviceType, EquipmentType, NetworkMode
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.graph import NetworkGraph
from gridwright.domain.hierarchy import Feeder
from gridwright.domain.network import Device, FeederNetwork

if TYPE_CHECKING:
    from gridwright.cim.mapping import CimModel


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class Finding(BaseModel):
    rule_id: str
    severity: Severity
    title: str
    message: str
    feeder_code: str
    element_ids: list[str] = Field(default_factory=list, description="node:/section:/device uid references")
    suggestion: str | None = None
    fix: list[dict[str, Any]] | None = Field(
        default=None, description="Edit commands that resolve the finding"
    )


class RuleParams(BaseModel):
    """Tunable limits. Learned from the imported network (the design profile) where it says something, else engineering practice."""

    nominal_kv: float = 11.0
    max_conductor_length_3p_m: float = 18_200.0
    max_transformers: int = 510
    max_installed_kva: float = 12_750.0
    max_firm_kva: float = 6_700.0
    max_dts_per_protective_device: int = 3
    fuse_ratio_min: float = 1.5
    fuse_ratio_max: float = 3.0
    phase_imbalance_pct: float = 20.0
    dt_loading_warn_pct: float = 80.0
    dt_loading_max_pct: float = 100.0
    demand_factor: float = Field(default=1.0, gt=0, le=1.5)
    geo_length_tolerance_pct: float = 10.0
    geo_length_tolerance_m: float = 5.0
    max_voltage_drop_pct: float = 5.0
    feeder_code_pattern: str = r"^[A-Z0-9]+-\d+(\.\d+)?KV-\d{6}$"
    # rules derived from the CIM reference feeders (rules/cim_practice.py)
    lv_max_kv: float = 1.0
    standard_transformer_kva: tuple[float, ...] = (
        # IEEE C57.12.20 / C57.12.34 / C57.12.38, IS 1180 and Indian utility (990 kVA), ABNT NBR 5440 ratings
        5, 10, 15, 16, 20, 25, 30, 37.5, 45, 50, 63, 75, 100, 112.5, 150, 160, 167, 200, 225, 250, 300, 315,
        333, 400, 500, 630, 750, 800, 990, 1000, 1250, 1500, 1600, 2000, 2500, 3150, 3750, 5000,
    )  # fmt: skip
    fuse_series_ratio_min: float = 1.0
    line_r_min_ohm_per_km: float = 0.001
    line_x_min_ohm_per_km: float = 0.001
    capacitor_v_min_pu: float = 0.9
    capacitor_v_max_pu: float = 1.1
    capacitor_max_reactive_ratio: float = 1.0
    der_max_dt_ratio: float = 1.0
    # hand-drawn SLD import (sketch rules, gridwright.sketch.validate)
    sketch_min_confidence: float = Field(default=0.6, ge=0, le=1)


@dataclass
class RuleContext:
    net: FeederNetwork
    library: EquipmentLibrary
    params: RuleParams = field(default_factory=RuleParams)
    feeder: Feeder | None = None
    other_feeder_nodes: dict[str, set[str]] = field(default_factory=dict)  # feeder code -> node ids
    load_flow: Any | None = None  # gridwright.analysis.loadflow.LoadFlowResult when available

    @cached_property
    def graph(self) -> NetworkGraph:
        return NetworkGraph(self.net)

    @cached_property
    def cim(self) -> CimModel:
        """The feeder in IEC CIM terms (built on first use by the CIM rules)."""
        from gridwright.cim.mapping import feeder_to_cim

        return feeder_to_cim(self.net, self.library, self.feeder)

    @property
    def mode(self) -> NetworkMode:
        return self.feeder.mode if self.feeder else NetworkMode.GEO

    def equipment(self, device: Device) -> Equipment | None:
        etype = EquipmentType.for_device(device.type)
        if etype is None or not device.equipment_id:
            return None
        return self.library.get(etype, device.equipment_id)

    @cached_property
    def node_kva(self) -> dict[str, float]:
        """Connected load (kVA x demand factor) at and below each energised node."""
        g = self.graph
        load_by_device: defaultdict[str, float] = defaultdict(float)
        for ld in self.net.loads:
            load_by_device[ld.device_id] += ld.kva
        own: defaultdict[str, float] = defaultdict(float)
        for d in self.net.devices:
            if d.type is DeviceType.SPOT_LOAD and d.id in load_by_device:
                edge = g.section_edge(d.section_id)
                if edge is not None:
                    own[edge.downstream] += load_by_device[d.id] * self.params.demand_factor
        totals: dict[str, float] = {}
        for node in reversed(g.order):
            totals[node] = own[node] + sum(totals[e.downstream] for e in g.children.get(node, []))
        return totals

    def section_kva(self, section_id: str) -> float:
        edge = self.graph.section_edge(section_id)
        return self.node_kva.get(edge.downstream, 0.0) if edge else 0.0

    def section_current_a(self, section_id: str) -> float:
        """Estimated peak current. 1-phase sections carry their load at line-to-neutral voltage."""
        kva = self.section_kva(section_id)
        section = self.graph.sections[section_id]
        if section.phase.size == 1:
            return kva / (self.params.nominal_kv / math.sqrt(3))
        if section.phase.size == 2:
            return kva / self.params.nominal_kv
        return kva / (math.sqrt(3) * self.params.nominal_kv)


CheckFn = Callable[[RuleContext], Iterable[Finding]]


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    severity: Severity
    category: str
    description: str
    check: CheckFn
    references: tuple[str, ...] = ()  # CIM classes the rule constrains, e.g. ("cim:ACLineSegment",)

    def finding(
        self,
        ctx: RuleContext,
        message: str,
        elements: Iterable[str] = (),
        *,
        severity: Severity | None = None,
        suggestion: str | None = None,
        fix: list[dict[str, Any]] | None = None,
    ) -> Finding:
        return Finding(
            rule_id=self.id,
            severity=severity or self.severity,
            title=self.title,
            message=message,
            feeder_code=ctx.net.feeder_code,
            element_ids=list(elements),
            suggestion=suggestion,
            fix=fix,
        )


CHECKS: dict[str, CheckFn] = {}  # rule id -> implementation, filled by the @rule decorator
REGISTRY: dict[str, Rule] = {}  # rule id -> rule with its rule-book metadata, bound by rules.engine


def rule(rule_id: str) -> Callable[[CheckFn], CheckFn]:
    """Register the implementation of a rule. Title, severity and texts come from the rule book."""

    def decorator(fn: CheckFn) -> CheckFn:
        if rule_id in CHECKS:
            raise ValueError(f"Duplicate rule id {rule_id}")
        CHECKS[rule_id] = fn
        return fn

    return decorator


def capped(ctx: RuleContext, r: Rule, findings: Iterable[Finding], limit: int = 25) -> Iterator[Finding]:
    """The first ``limit`` findings of a rule, then one summary finding for the rest."""
    extra = 0
    for i, f in enumerate(findings):
        if i < limit:
            yield f
        else:
            extra += 1
    if extra:
        yield r.finding(ctx, f"... and {extra} more findings of this rule")


def section_ref(section_id: str) -> str:
    return f"section:{section_id}"


def node_ref(node_id: str) -> str:
    return f"node:{node_id}"
