"""Islanding for the reliability study: which supply points keep supply on their own DER during an outage.

Pure functions over the reliability study's energised radial tree (``reliability._Tree``: ``children``,
``edge_of``, ``tin``/``tout`` Euler ranges, ``order``, ``f`` the feeder). No OpenDSS here.

An **island** is the subtree below an isolating section (a breaker, recloser, fuse, switch or sectionalizer that can
separate it) whose DER can carry it:

* a grid-forming source exists (battery or generator kW > 0);
* firm power covers the island's load: ``battery_kw + generator_kw + pv_kw x pv_credit >= load_kw``;
* the battery covers the outage: ``battery_kwh >= (load_kw - generator_kw - pv_kw x pv_energy_credit) x hours``
  (a generator that covers the load alone runs indefinitely).

How the reliability model uses it: a permanent fault on section ``s`` interrupts the protective zone and, after
``t_sw``, everything below the isolating point ``i`` waits ``rep[s]`` for the repair. An island inside the part
below ``i`` that does not contain the faulted section opens its own isolating device and runs on its DER; its supply
points are then interrupted for ``t_sw`` only (the island forms after the fault is isolated; momentary or seamless
transfer is not credited). :func:`relieved_islands` returns those islands for one fault, outermost first and never
nested, so the caller can subtract ``lp x (rep[s] - t_sw)`` hours over each island's subtree.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Island:
    """A part of the feeder that can run on its own DER."""

    root: str  # first node inside the island (downstream node of ``section``)
    section: str  # isolating section at its boundary
    load_kw: float  # island load during an outage (average, as the reliability study's ENS uses)
    battery_kw: float = 0.0
    battery_kwh: float = 0.0  # usable energy
    generator_kw: float = 0.0
    pv_kw: float = 0.0
    pv_credit: float = 0.0  # share of PV kW counted as firm power
    pv_energy_credit: float = 0.0  # share of PV kW counted as average output over the outage

    @property
    def firm_kw(self) -> float:
        return self.battery_kw + self.generator_kw + self.pv_kw * self.pv_credit

    def ride_through_h(self) -> float:
        """Hours the island carries its load (``inf`` when generators alone cover it; 0 when it cannot form)."""
        if self.load_kw <= 0:
            return math.inf
        if self.battery_kw + self.generator_kw <= 0 or self.firm_kw < self.load_kw:
            return 0.0
        deficit = self.load_kw - self.generator_kw - self.pv_kw * self.pv_energy_credit
        if deficit <= 0:
            return math.inf
        return self.battery_kwh / deficit

    def can_supply(self, hours: float) -> bool:
        return self.ride_through_h() >= hours


def der_by_node(der: Iterable[dict[str, Any]], usable_share: float = 0.8) -> dict[str, dict[str, float]]:
    """Sum DER per node from ``island.circuit_der`` entries (kind pv | bess | generator, kw, kwh); battery energy
    is taken as ``usable_share`` of the nameplate (``soc_max - soc_min``)."""
    out: dict[str, dict[str, float]] = {}
    for d in der:
        node = d.get("node")
        if not node:
            continue
        acc = out.setdefault(node, {"pv_kw": 0.0, "battery_kw": 0.0, "battery_kwh": 0.0, "generator_kw": 0.0})
        kind = d.get("kind")
        if kind == "pv":
            acc["pv_kw"] += float(d.get("kw") or 0)
        elif kind == "bess":
            acc["battery_kw"] += float(d.get("kw") or 0)
            acc["battery_kwh"] += float(d.get("kwh") or 0) * usable_share
        elif kind == "generator":
            acc["generator_kw"] += float(d.get("kw") or 0)
    return out


def _subtree_total(tree: Any, values: dict[str, float]) -> list[float]:
    """Prefix sums over the Euler order: subtree(n) = pre[tout[n] + 1] - pre[tin[n]]."""
    pre = [0.0]
    for n in tree.order:
        pre.append(pre[-1] + float(values.get(n, 0.0)))
    return pre


def find_islands(
    tree: Any,
    isolating: set[str],
    node_kw: dict[str, float],
    der: dict[str, dict[str, float]],
    pv_credit: float = 0.0,
    pv_energy_credit: float = 0.0,
) -> list[Island]:
    """One candidate per isolating section: the subtree below it, with its load and DER. Kept when it has a
    grid-forming source and firm power for its load; ``ride_through_h`` then decides per outage."""
    sums = {
        key: _subtree_total(tree, {n: v.get(key, 0.0) for n, v in der.items()})
        for key in ("pv_kw", "battery_kw", "battery_kwh", "generator_kw")
    }
    load = _subtree_total(tree, node_kw)
    out = []
    for root in tree.order:
        sid = tree.edge_of.get(root)
        if sid is None or sid not in isolating:
            continue
        a, b = tree.tin[root], tree.tout[root] + 1
        isl = Island(
            root=root,
            section=sid,
            load_kw=load[b] - load[a],
            battery_kw=sums["battery_kw"][b] - sums["battery_kw"][a],
            battery_kwh=sums["battery_kwh"][b] - sums["battery_kwh"][a],
            generator_kw=sums["generator_kw"][b] - sums["generator_kw"][a],
            pv_kw=sums["pv_kw"][b] - sums["pv_kw"][a],
            pv_credit=pv_credit,
            pv_energy_credit=pv_energy_credit,
        )
        if isl.battery_kw + isl.generator_kw > 0 and isl.firm_kw >= isl.load_kw:
            out.append(isl)
    return out


def served_by_island(tree: Any, islands: list[Island]) -> dict[str, str]:
    """Node -> root of the outermost island that contains it (nodes in no island are absent)."""
    out: dict[str, str] = {}
    for isl in sorted(islands, key=lambda x: tree.tin[x.root]):
        if isl.root in out:
            continue  # nested in an island already mapped
        for k in range(tree.tin[isl.root], tree.tout[isl.root] + 1):
            out.setdefault(tree.order[k], isl.root)
    return out


def relieved_islands(
    tree: Any, islands: list[Island], fault_section: str, iso_root: str, outage_h: float
) -> list[Island]:
    """Islands that keep supply while ``fault_section`` is repaired: inside the part isolated below ``iso_root``,
    not containing the fault, and able to ride through ``outage_h``. Outermost only, so subtrees never overlap."""
    faulted = tree.f.sections[fault_section].downstream
    if faulted not in tree.tin or iso_root not in tree.tin:
        return []
    lo, hi, fpos = tree.tin[iso_root], tree.tout[iso_root], tree.tin[faulted]
    kept: list[Island] = []
    end = -1
    for isl in sorted(islands, key=lambda x: (tree.tin[x.root], -tree.tout[x.root])):
        a, b = tree.tin[isl.root], tree.tout[isl.root]
        if not lo <= a <= hi or a <= end:
            continue
        if a <= fpos <= b:  # the island contains the faulted section
            continue
        if not isl.can_supply(outage_h):
            continue
        kept.append(isl)
        end = b
    return kept
