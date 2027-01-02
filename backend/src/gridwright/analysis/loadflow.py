"""Unbalanced radial load flow by backward/forward sweep.

Model (adequate for planning studies of radial 11 kV feeders):

* Each phase is solved separately with the positive-sequence impedance of the conductors
  (``R1 + jX1`` per km x length, divided by parallel cables). Mutual coupling is neglected.
* Loads are constant power, split evenly over their phases, placed at the downstream node of their section.
* Transformer impedance is neglected; LV loads are referred to the primary node of their transformer.
* The source has a fixed voltage behind its Thevenin impedance (when known).

The result feeds rules LOAD-001 (ampacity) and VD-001 (voltage drop).
"""

from __future__ import annotations

import cmath
import math
from collections import defaultdict
from dataclasses import dataclass, field

from gridwright.domain.enums import DeviceType, EquipmentType
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.graph import NetworkGraph
from gridwright.domain.network import FeederNetwork

PHASES = ("A", "B", "C")
ANGLE = {"A": 0.0, "B": -2 * math.pi / 3, "C": 2 * math.pi / 3}


def loss_quantity(kw: float) -> tuple[float | str, str]:
    """Keep sub-kW losses visible within the card renderer's three decimal places."""
    if 0 < abs(kw) < 1:
        watts = round(kw * 1000, 3)
        if not watts:
            return ("<0.001" if kw > 0 else ">-0.001"), "W"
        return watts, "W"
    return round(kw, 3), "kW"


def loss_text(kw: float | None) -> str:
    if kw is None:
        return "unavailable"
    value, unit = loss_quantity(kw)
    number = f"{value:.3f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)
    return f"{number} {unit}"


def loss_percent(pct: float) -> str:
    return "<0.01%" if 0 < pct < 0.01 else f"{pct:.2f}%"


@dataclass
class LoadFlowResult:
    converged: bool
    iterations: int
    base_kv_ll: float
    voltage_pu: dict[str, dict[str, float]] = field(default_factory=dict)  # node -> phase -> |V| pu
    current_a: dict[str, dict[str, float]] = field(default_factory=dict)  # section -> phase -> |I| A
    losses_kw: float = 0.0
    load_kw: float = 0.0
    load_kvar: float = 0.0

    @property
    def min_voltage_pu(self) -> dict[str, float]:
        return {n: min(v.values()) for n, v in self.voltage_pu.items() if v}

    def section_current_a(self, section_id: str) -> float:
        return max(self.current_a.get(section_id, {}).values(), default=0.0)

    def summary(self) -> dict[str, float | bool | int | str]:
        mins = self.min_voltage_pu
        pct = self.losses_kw / self.load_kw * 100 if self.load_kw else 0.0
        worst = min(mins.items(), key=lambda kv: kv[1], default=("", 1.0))
        max_i = max(
            ((sid, self.section_current_a(sid)) for sid in self.current_a),
            key=lambda x: x[1],
            default=("", 0.0),
        )
        return {
            "converged": self.converged,
            "iterations": self.iterations,
            "min_voltage_pu": round(worst[1], 4),
            "min_voltage_node": worst[0],
            "max_voltage_drop_pct": round((1 - worst[1]) * 100, 2),
            "max_current_a": round(max_i[1], 1),
            "max_current_section": max_i[0],
            # Preserve milliwatts in the API and tool export, including smaller nonzero values.
            "losses_kw": round(self.losses_kw, 6) or self.losses_kw,
            "load_kw": round(self.load_kw, 1),
            "load_kvar": round(self.load_kvar, 1),
            "losses_pct": round(pct, 6) or pct,
        }


def _section_impedance(
    net: FeederNetwork, graph: NetworkGraph, library: EquipmentLibrary
) -> dict[str, complex]:
    z: dict[str, complex] = defaultdict(complex)
    for d in net.devices:
        if not d.type.is_conductor or not d.length_m:
            continue
        etype = EquipmentType.CABLE if d.type is DeviceType.CABLE else EquipmentType.OVERHEAD_LINE
        eq = library.get(etype, d.equipment_id) if d.equipment_id else None
        if eq is None:
            continue
        r, x = eq.params.get("r1_ohm_per_km"), eq.params.get("x1_ohm_per_km")
        if not isinstance(r, int | float) or not isinstance(x, int | float):
            continue
        parallel = float(d.attributes.get("parallel_cables") or 1) or 1.0
        z[d.section_id] += complex(r, x) * d.length_m / 1000 / parallel
    return z


def run_load_flow(
    net: FeederNetwork,
    library: EquipmentLibrary,
    *,
    nominal_kv: float = 11.0,
    tolerance_pu: float = 1e-6,
    max_iterations: int = 50,
) -> LoadFlowResult:
    g = NetworkGraph(net)
    kv_ll = net.source.kvll if net.source and net.source.kvll else nominal_kv
    v_base = kv_ll * 1000 / math.sqrt(3)
    z = _section_impedance(net, g, library)
    z_src = (
        complex(net.source.impedance.r1, net.source.impedance.x1)
        if net.source and net.source.impedance
        else 0j
    )

    head = net.head_node_id
    node_phases: dict[str, tuple[str, ...]] = {head: PHASES}
    for node in g.order[1:]:
        edge = g.parent[node]
        section_phases = g.sections[edge.section_id].phase.conductors
        node_phases[node] = tuple(
            p for p in PHASES if p in section_phases and p in node_phases[edge.upstream]
        )

    # Loads (VA per phase) at the downstream node of their section.
    load_kva: dict[str, float] = defaultdict(float)
    pf: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for ld in net.loads:
        load_kva[ld.device_id] += ld.kva
        pf[ld.device_id].append((ld.kva, ld.power_factor_pct))
    s_node: dict[str, dict[str, complex]] = defaultdict(lambda: defaultdict(complex))
    total_p = total_q = 0.0
    for d in net.devices:
        if d.type is not DeviceType.SPOT_LOAD or d.id not in load_kva:
            continue
        load_edge = g.section_edge(d.section_id)
        if load_edge is None:
            continue
        phases = node_phases.get(load_edge.downstream, ())
        if not phases:
            continue
        for kva, pf_pct in pf[d.id]:
            p = kva * pf_pct / 100
            q = math.sqrt(max(kva * kva - p * p, 0.0))
            total_p, total_q = total_p + p, total_q + q
            for ph in phases:
                s_node[load_edge.downstream][ph] += complex(p, q) * 1000 / len(phases)

    v: dict[str, dict[str, complex]] = {
        n: {ph: cmath.rect(v_base, ANGLE[ph]) for ph in phs} for n, phs in node_phases.items()
    }
    i_sec: dict[str, dict[str, complex]] = {}
    converged, iteration = False, 0
    for iteration in range(1, max_iterations + 1):  # noqa: B007 - reported after the loop
        # backward sweep: accumulate currents from leaves to the source
        i_node: dict[str, dict[str, complex]] = {
            n: {ph: (s_node[n][ph] / v[n][ph]).conjugate() if s_node[n][ph] else 0j for ph in phs}
            for n, phs in node_phases.items()
        }
        i_sec = {}
        for node in reversed(g.order[1:]):
            edge = g.parent[node]
            i_sec[edge.section_id] = dict(i_node[node])
            for ph, cur in i_node[node].items():
                i_node[edge.upstream][ph] = i_node[edge.upstream].get(ph, 0j) + cur
        # forward sweep: voltages from the source outwards
        max_delta = 0.0
        head_current = i_node.get(head, {})
        new_head = {ph: cmath.rect(v_base, ANGLE[ph]) - z_src * head_current.get(ph, 0j) for ph in PHASES}
        max_delta = max(abs(new_head[ph] - v[head][ph]) for ph in PHASES) / v_base
        v[head] = new_head
        for node in g.order[1:]:
            edge = g.parent[node]
            zs = z.get(edge.section_id, 0j)
            for ph in node_phases[node]:
                new = v[edge.upstream][ph] - zs * i_sec[edge.section_id].get(ph, 0j)
                max_delta = max(max_delta, abs(new - v[node][ph]) / v_base)
                v[node][ph] = new
        if max_delta < tolerance_pu:
            converged = True
            break

    losses = (
        sum(abs(cur) ** 2 * z.get(sid, 0j).real for sid, phs in i_sec.items() for cur in phs.values()) / 1000
    )
    return LoadFlowResult(
        converged=converged,
        iterations=iteration,
        base_kv_ll=kv_ll,
        voltage_pu={n: {ph: abs(val) / v_base for ph, val in phs.items()} for n, phs in v.items()},
        current_a={sid: {ph: abs(cur) for ph, cur in phs.items()} for sid, phs in i_sec.items()},
        losses_kw=losses,
        load_kw=total_p,
        load_kvar=total_q,
    )
