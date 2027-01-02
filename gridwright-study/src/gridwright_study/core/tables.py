"""Result tables: every section, transformer, node, load, device and lateral of a solve, and the query over them.

The summary of a study names the worst point only. These tables answer the rest ("which five transformers are closest
to their rating", "power factor of each lateral", "voltage at N47"). They are built while the engine still holds the
solve, stored beside the overlays (``tables/<kind>@<level>.json.gz``), and read through :func:`query`
(``GET /studies/{id}/elements``, MCP ``get_elements``). Columns and units: ``docs/results-table.md``.

Laterals: the main line is followed from the feeder head, at each branch towards the largest connected load, down to
the last medium-voltage node. Everything that leaves it is a ``lateral`` named after its first section, or a ``tap``
when it feeds a single load point.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import opendssdirect as dss

from gridwright_study.core.engine import Engine, Snapshot, power_factor
from gridwright_study.core.feeder import CONDUCTORS, SQRT3, Feeder, SectionInfo
from gridwright_study.core.multifeeder import SUBSTATION_KEY
from gridwright_study.errors import InvalidRequest, NotFound

MAIN = "main"
DEAD_PU = 0.05  # below this a node has no supply

#: kind -> column -> (digits, unit, meaning). ``digits`` None = text or a whole number, kept as it is.
COLUMNS: dict[str, dict[str, tuple[int | None, str, str]]] = {
    "sections": {
        "id": (None, "", "section id"),
        "from_node": (None, "", "end nearer the source"),
        "to_node": (None, "", "far end"),
        "lateral": (None, "", "'main' or the first section of its lateral"),
        "phases": (None, "", "phases"),
        "conductor": (None, "", "conductor equipment"),
        "length_m": (1, "m", "conductor length"),
        "kw": (2, "kW", "active power entering it (negative = towards the source)"),
        "kvar": (2, "kvar", "reactive power entering it"),
        "pf": (4, "", "power factor of that flow"),
        "current_a": (2, "A", "highest phase current"),
        "rating_a": (1, "A", "conductor rating"),
        "loading_pct": (2, "%", "current over rating"),
        "spare_a": (1, "A", "rating minus current"),
        "losses_kw": (4, "kW", "active losses"),
        "drop_pct": (4, "%", "voltage lost along it, % of nominal"),
        "v_end_pu": (5, "pu", "lowest phase voltage at its far end"),
        "load_below_kw": (2, "kW", "load supplied beyond it, along the network's normal direction"),
    },
    "transformers": {
        "id": (None, "", "transformer:<id>"),
        "label": (None, "", "label in the network"),
        "section": (None, "", "section it is on"),
        "node": (None, "", "secondary node"),
        "lateral": (None, "", "'main' or the first section of its lateral"),
        "equipment": (None, "", "transformer equipment"),
        "rating_kva": (1, "kVA", "rating"),
        "kw": (2, "kW", "active power through it"),
        "kvar": (2, "kvar", "reactive power through it"),
        "kva": (2, "kVA", "apparent power through it"),
        "pf": (4, "", "power factor"),
        "loading_pct": (2, "%", "kVA over rating"),
        "spare_kva": (2, "kVA", "rating minus kVA"),
        "losses_kw": (4, "kW", "active losses"),
        "v_secondary_pu": (5, "pu", "lowest phase voltage on the secondary"),
    },
    "nodes": {
        "id": (None, "", "node id"),
        "label": (None, "", "label in the network"),
        "lateral": (None, "", "'main' or the first section of its lateral"),
        "phases": (None, "", "phases"),
        "kv": (3, "kV", "nominal voltage, line to line (line to neutral when single-phase)"),
        "supplied": (None, "", "false when it has no voltage"),
        "v_min_pu": (5, "pu", "lowest phase voltage"),
        "v_max_pu": (5, "pu", "highest phase voltage"),
        "low_margin_pu": (5, "pu", "room above the lower limit (negative = broken)"),
        "high_margin_pu": (5, "pu", "room below the upper limit (negative = broken)"),
        "drop_pct": (3, "%", "voltage lost since the feeder head, % of nominal"),
        "unbalance_pct": (3, "%", "voltage unbalance factor"),
        "load_kw": (2, "kW", "load supplied at the node"),
        "distance_km": (3, "km", "line length from the feeder head"),
    },
    "loads": {
        "id": (None, "", "spot_load:<device> or scenario:<edit>"),
        "customer": (None, "", "customer id or label"),
        "consumer_class": (None, "", "consumer class"),
        "node": (None, "", "node"),
        "transformer": (None, "", "transformer that feeds it"),
        "lateral": (None, "", "'main' or the first section of its lateral"),
        "kw": (3, "kW", "active power drawn"),
        "kvar": (3, "kvar", "reactive power drawn"),
        "kva": (3, "kVA", "apparent power drawn"),
        "pf": (4, "", "power factor"),
        "v_min_pu": (5, "pu", "lowest phase voltage at its node"),
    },
    "devices": {
        "id": (None, "", "<type>:<id> of a switch, breaker, fuse, recloser or sectionalizer"),
        "type": (None, "", "device type"),
        "section": (None, "", "section it is on"),
        "lateral": (None, "", "'main' or the first section of its lateral"),
        "state": (None, "", "open or closed in this solve"),
        "current_a": (2, "A", "current through it"),
        "rating_a": (1, "A", "rated current"),
        "loading_pct": (2, "%", "current over rated current"),
        "load_below_kw": (2, "kW", "load supplied beyond it, along the network's normal direction"),
    },
    "laterals": {
        "id": (None, "", "'main' or the first section"),
        "type": (None, "", "main, lateral (several load points) or tap (one)"),
        "from_node": (None, "", "where it leaves the main line"),
        "phases": (None, "", "phases at its start"),
        "sections": (None, "", "number of sections"),
        "length_km": (3, "km", "total line length"),
        "load_points": (None, "", "nodes with load"),
        "load_kw": (2, "kW", "load supplied on it"),
        "kw": (2, "kW", "active power at its start"),
        "kvar": (2, "kvar", "reactive power at its start"),
        "pf": (4, "", "power factor at its start"),
        "losses_kw": (4, "kW", "active losses"),
        "v_end_pu": (5, "pu", "lowest voltage on it"),
        "worst_node": (None, "", "node with that voltage"),
        "max_loading_pct": (2, "%", "highest conductor loading on it"),
        "worst_section": (None, "", "section with that loading"),
    },
}
KINDS = tuple(COLUMNS)
DEFAULT_SORT = {
    "sections": "loading_pct",
    "transformers": "loading_pct",
    "nodes": "v_min_pu",
    "loads": "kw",
    "devices": "current_a",
    "laterals": "kw",
}
#: Columns whose low values are the ones to look at first.
LOW_FIRST = {
    "v_min_pu",
    "v_end_pu",
    "v_secondary_pu",
    "pf",
    "low_margin_pu",
    "high_margin_pu",
    "spare_a",
    "spare_kva",
}
#: Columns that may be added up over rows.
SUMS = {
    "sections": ("length_m", "losses_kw"),
    "transformers": ("rating_kva", "kw", "kvar", "losses_kw"),
    "nodes": ("load_kw",),
    "loads": ("kw", "kvar"),
    "devices": (),
    "laterals": ("length_km", "load_kw", "losses_kw"),
}
MAX_TOP = 200
#: Less active power than this is charging current or rounding, not a flow with a power factor.
NO_FLOW_KW = 0.05


# ---------------------------------------------------------------------------------------------- topology
@dataclass
class Layout:
    """What does not change between solves of one feeder: laterals, distances, the radial tree."""

    lateral_of_section: dict[str, str] = field(default_factory=dict)
    lateral_of_node: dict[str, str] = field(default_factory=dict)
    laterals: dict[str, dict[str, Any]] = field(default_factory=dict)  # id -> {from_node, first, type}
    tree: list[tuple[str, str, str]] = field(default_factory=list)  # (section, upstream, downstream), head first
    distance_m: dict[str, float] = field(default_factory=dict)
    transformer_of: dict[str, str] = field(default_factory=dict)  # node -> transformer uid that feeds it
    feeder_of: dict[str, str] = field(default_factory=dict)  # several feeders: "node:x" / "section:x" -> code

    def beyond(self, per_node: dict[str, float]) -> tuple[dict[str, float], dict[str, float]]:
        """A quantity per node added up towards the head: (per section, everything beyond it; per node, with it)."""
        node = dict(per_node)
        section = {}
        for sid, up, down in reversed(self.tree):
            section[sid] = node.get(down, 0.0)
            node[up] = node.get(up, 0.0) + section[sid]
        return section, node


def _length(sec: SectionInfo) -> float:
    return sum(float(d.get("length_m") or 0) for d in sec.devices if d["type"] in CONDUCTORS)


def _tree(feeder: Feeder) -> dict[str, list[SectionInfo]]:
    """Children of each node over the radial tree: closed paths first, like the feeder's own orientation."""
    by_node: dict[str, list[SectionInfo]] = {}
    for s in feeder.sections.values():
        if s.upstream and s.downstream:
            by_node.setdefault(s.upstream, []).append(s)
    children: dict[str, list[SectionInfo]] = {}
    seen, queue, waiting = {feeder.head}, deque([feeder.head]), deque()
    while queue or waiting:
        if queue:
            node = queue.popleft()
            found = by_node.get(node, [])
            waiting.extend(s for s in found if not s.energised)
            found = [s for s in found if s.energised]
        else:
            found = [waiting.popleft()]
        for s in found:
            if s.downstream in seen or s.downstream is None or s.upstream is None:
                continue
            seen.add(s.downstream)
            children.setdefault(s.upstream, []).append(s)
            queue.append(s.downstream)
    return children


def layout(feeder: Feeder, node_kw: dict[str, float], feeder_of: dict[str, str] | None = None) -> Layout:
    """``node_kw``: connected load per node. ``feeder_of``: several feeders joined at a substation bus
    (``core/multifeeder.py``); each then has its own main line, ``main:<feeder>``."""
    out = Layout(feeder_of=feeder_of or {})
    children = _tree(feeder)
    order: list[str] = []
    queue = deque([feeder.head])
    out.distance_m[feeder.head] = 0.0
    while queue:
        node = queue.popleft()
        order.append(node)
        for s in children.get(node, []):
            end = str(s.downstream)
            out.tree.append((s.id, node, end))
            out.distance_m[end] = out.distance_m[node] + _length(s)
            own = next((f"transformer:{d['id']}" for d in s.devices if d["type"] == "transformer"), None)
            if tr := own or out.transformer_of.get(node):
                out.transformer_of[end] = tr
            queue.append(end)
    _, below = out.beyond({n: node_kw.get(n, 0.0) for n in order})
    _, size = out.beyond(dict.fromkeys(order, 1.0))
    _, points = out.beyond({n: float(node_kw.get(n, 0.0) > 0) for n in order})

    def is_mv(node: str) -> bool:
        return feeder.node_kv_ln.get(node, 0.0) > 1.0

    def claim(lateral: str, first: SectionInfo) -> None:
        stack = [first]
        while stack:
            s = stack.pop()
            out.lateral_of_section[s.id] = lateral
            out.lateral_of_node[str(s.downstream)] = lateral
            stack.extend(children.get(str(s.downstream), []))

    roots = {MAIN: feeder.head}
    if feeder_of:
        roots = {}
        for node in order:
            code = feeder_of.get(f"node:{node}")
            if code and code != SUBSTATION_KEY and f"{MAIN}:{code}" not in roots:
                roots[f"{MAIN}:{code}"] = node
    for main, root in roots.items():
        out.laterals[main] = {"from_node": root, "first": None, "type": "main"}
        out.lateral_of_node[root] = main
        node: str | None = root
        while node is not None:
            kids = children.get(node, [])
            onward = [s for s in kids if s.energised and (is_mv(str(s.downstream)) or not is_mv(root))]
            best = max(onward, key=lambda s: (below[str(s.downstream)], size[str(s.downstream)], s.id), default=None)
            for s in kids:
                if s is best:
                    continue
                end = str(s.downstream)
                kind = "tap" if points[end] <= 1 else "lateral"
                out.laterals[s.id] = {"from_node": node, "first": s.id, "type": kind}
                claim(s.id, s)
            if best is None:
                break
            out.lateral_of_section[best.id] = main
            out.lateral_of_node[str(best.downstream)] = main
            if out.laterals[main]["first"] is None:
                out.laterals[main]["first"] = best.id
            node = str(best.downstream)
    return out


# ---------------------------------------------------------------------------------------------- building
def _terminal_power() -> tuple[float, float]:
    """kW, kvar into terminal 1 of the active element."""
    pw, n = dss.CktElement.Powers(), dss.CktElement.NumConductors()
    return sum(pw[0 : 2 * n : 2]), sum(pw[1 : 2 * n : 2])


def _round(kind: str, row: dict[str, Any]) -> list[Any]:
    out = []
    for name, (digits, _, _) in COLUMNS[kind].items():
        v = row.get(name)
        out.append(round(v, digits) if digits is not None and isinstance(v, (int, float)) else v)
    return out


def build(
    engine: Engine, feeder: Feeder, snap: Snapshot, limits: dict[str, float], lay: Layout
) -> dict[str, list[list[Any]]]:
    """Rows per kind (values in the order of :data:`COLUMNS`) of the solve the engine holds now."""
    names = engine.names
    volts = {n: v for n, v in snap.node_vmin_pu.items() if v > DEAD_PU}
    flow: dict[str, tuple[float, float]] = {}
    losses: dict[str, float] = {}
    wires: dict[str, tuple[float, float, float]] = {}  # section -> (loading, A, rating) of its worst conductor
    rows: dict[str, list[dict[str, Any]]] = {k: [] for k in KINDS}

    node_kw: dict[str, float] = {}
    for name, info in names.loads.items():
        dss.Circuit.SetActiveElement(f"load.{name}")
        kw, kvar = _terminal_power()
        node_kw[info["node"]] = node_kw.get(info["node"], 0.0) + kw
        device = str(info["device_id"])
        added = device.startswith("scenario-")
        rows["loads"].append(
            {
                "id": f"scenario:{device.removeprefix('scenario-')}" if added else f"spot_load:{device}",
                "customer": info.get("customer_id"),
                "consumer_class": info.get("consumer_class"),
                "node": info["node"],
                "transformer": lay.transformer_of.get(info["node"]),
                "lateral": lay.lateral_of_node.get(info["node"]),
                "kw": kw,
                "kvar": kvar,
                "kva": math.hypot(kw, kvar),
                "pf": _pf(kw, kvar),
                "v_min_pu": volts.get(info["node"]),
            }
        )
    below, _ = lay.beyond(node_kw)

    for full, ref in names.elements.items():
        if not ref.section or ref.kind not in ("conductor", "switch", "jumper", "transformer", "regulator"):
            continue
        dss.Circuit.SetActiveElement(full)
        loss = dss.CktElement.Losses()[0] / 1000
        losses[ref.section] = losses.get(ref.section, 0.0) + loss
        kw, kvar = _terminal_power()
        if names.section_head.get(ref.section) == full:
            flow[ref.section] = (kw, kvar)
        if ref.kind in ("conductor", "switch"):
            amps = max(dss.CktElement.CurrentsMagAng()[0 : 2 * dss.CktElement.NumPhases() : 2], default=0.0)
            rating = ref.rating or 0.0
            pct = amps / rating * 100 if rating else None
            if ref.kind == "conductor" and (pct or 0.0) >= wires.get(ref.section, (-1.0,))[0]:
                wires[ref.section] = (pct or 0.0, amps, rating)
            if ref.kind == "switch" and ref.device:
                rows["devices"].append(
                    {
                        "id": ref.device,
                        "type": ref.device.split(":", 1)[0],
                        "section": ref.section,
                        "lateral": lay.lateral_of_section.get(ref.section),
                        "state": "open" if ref.device in snap.open_switches else "closed",
                        "current_a": amps,
                        "rating_a": rating or None,
                        "loading_pct": pct,
                        "load_below_kw": below.get(ref.section),
                    }
                )
        elif ref.kind == "transformer" and ref.device:
            dev = feeder.devices.get(ref.device) or {}
            node, kva = feeder.sections[ref.section].downstream, math.hypot(kw, kvar)
            rating = ref.rating or 0.0
            rows["transformers"].append(
                {
                    "id": ref.device,
                    "label": dev.get("label") or feeder.node_label.get(node or ""),
                    "section": ref.section,
                    "node": node,
                    "lateral": lay.lateral_of_section.get(ref.section),
                    "equipment": dev.get("equipment_id"),
                    "rating_kva": rating or None,
                    "kw": kw,
                    "kvar": kvar,
                    "kva": kva,
                    "pf": _pf(kw, kvar),
                    "loading_pct": kva / rating * 100 if rating else None,
                    "spare_kva": rating - kva if rating else None,
                    "losses_kw": loss,
                    "v_secondary_pu": volts.get(node or ""),
                }
            )

    for sid, sec in feeder.sections.items():
        if sec.upstream is None:
            continue
        kw, kvar = flow.get(sid, (0.0, 0.0))
        pct, amps, rating = wires.get(sid, (None, None, None))
        a, b = volts.get(sec.upstream), volts.get(sec.downstream or "")
        rows["sections"].append(
            {
                "id": sid,
                "from_node": sec.upstream,
                "to_node": sec.downstream,
                "lateral": lay.lateral_of_section.get(sid),
                "phases": "".join(sec.phases),
                "conductor": next((d.get("equipment_id") for d in sec.devices if d["type"] in CONDUCTORS), None),
                "length_m": _length(sec),
                "kw": kw,
                "kvar": kvar,
                "pf": _pf(kw, kvar),
                "current_a": amps,
                "rating_a": rating or None,
                "loading_pct": pct if rating else None,
                "spare_a": rating - amps if rating and amps is not None else None,
                "losses_kw": losses.get(sid, 0.0),
                "drop_pct": (a - b) * 100 if a is not None and b is not None else None,
                "v_end_pu": b,
                "load_below_kw": below.get(sid),
            }
        )

    vmin, vmax = limits["vmin_pu"], limits["vmax_pu"]
    head = volts.get(feeder.head)
    for nid in feeder.order:
        v = volts.get(nid)
        high = snap.node_vmax_pu.get(nid) if v is not None else None
        phases = feeder.node_phases.get(nid, ())
        rows["nodes"].append(
            {
                "id": nid,
                "label": feeder.node_label.get(nid),
                "lateral": lay.lateral_of_node.get(nid),
                "phases": "".join(phases),
                "kv": feeder.node_kv_ln.get(nid, 0.0) * (SQRT3 if len(phases) > 1 else 1),
                "supplied": v is not None,
                "v_min_pu": v,
                "v_max_pu": high,
                "low_margin_pu": v - vmin if v is not None else None,
                "high_margin_pu": vmax - high if high is not None else None,
                "drop_pct": (head - v) * 100 if head is not None and v is not None else None,
                "unbalance_pct": snap.node_unbalance_pct.get(nid),
                "load_kw": node_kw.get(nid, 0.0),
                "distance_km": lay.distance_m.get(nid, 0.0) / 1000,
            }
        )
    for site in snap.sites.values():  # the ends of new lines to places away from the network
        rating = site["current_a"] / site["loading_pct"] * 100 if site["loading_pct"] else None
        new = {"id": f"scenario:{site['index']}", "lateral": lay.lateral_of_node.get(site["node"])}
        rows["nodes"].append(
            {
                **new,
                "label": site["label"],
                "supplied": site["v_min_pu"] > DEAD_PU,
                "v_min_pu": site["v_min_pu"],
                "v_max_pu": site["v_max_pu"],
                "low_margin_pu": site["v_min_pu"] - vmin,
                "high_margin_pu": vmax - site["v_max_pu"],
                "drop_pct": (head - site["v_min_pu"]) * 100 if head is not None else None,
                "distance_km": (lay.distance_m.get(site["node"], 0.0) + site["length_m"]) / 1000,
            }
        )
        rows["sections"].append(
            {
                **new,
                "from_node": site["node"],
                "to_node": site["label"],
                "conductor": "default",
                "length_m": site["length_m"],
                "current_a": site["current_a"],
                "rating_a": rating,
                "loading_pct": site["loading_pct"],
                "spare_a": rating - site["current_a"] if rating else None,
                "losses_kw": site["losses_kw"],
                "v_end_pu": site["v_min_pu"],
            }
        )
    rows["laterals"] = _lateral_rows(feeder, lay, flow, losses, wires, volts, node_kw)
    return {k: [_round(k, r) for r in v] for k, v in rows.items()}


def _lateral_rows(
    feeder: Feeder,
    lay: Layout,
    flow: dict[str, tuple[float, float]],
    losses: dict[str, float],
    wires: dict[str, tuple[float, float, float]],
    volts: dict[str, float],
    node_kw: dict[str, float],
) -> list[dict[str, Any]]:
    sections: dict[str, list[str]] = {}
    nodes: dict[str, list[str]] = {}
    for sid, lat in lay.lateral_of_section.items():
        sections.setdefault(lat, []).append(sid)
    for nid, lat in lay.lateral_of_node.items():
        nodes.setdefault(lat, []).append(nid)
    out = []
    for lat, info in lay.laterals.items():
        sids, nids = sections.get(lat, []), nodes.get(lat, [])
        first = info["first"]
        kw, kvar = flow.get(first or "", (0.0, 0.0))
        low = min((n for n in nids if n in volts), key=lambda n: volts[n], default=None)
        hot = max((s for s in sids if s in wires and wires[s][2]), key=lambda s: wires[s][0], default=None)
        out.append(
            {
                "id": lat,
                "type": info["type"],
                "from_node": info["from_node"],
                "phases": "".join(feeder.sections[first].phases) if first else None,
                "sections": len(sids),
                "length_km": sum(_length(feeder.sections[s]) for s in sids) / 1000,
                "load_points": sum(1 for n in nids if node_kw.get(n, 0.0) > 0),
                "load_kw": sum(node_kw.get(n, 0.0) for n in nids),
                "kw": kw,
                "kvar": kvar,
                "pf": _pf(kw, kvar),
                "losses_kw": sum(losses.get(s, 0.0) for s in sids),
                "v_end_pu": volts[low] if low else None,
                "worst_node": low,
                "max_loading_pct": wires[hot][0] if hot else None,
                "worst_section": hot,
            }
        )
    return out


class Recorder:
    """Collects the tables of a study's solves: one document per kind and load level."""

    def __init__(self, feeder: Feeder, limits: dict[str, float], lay: Layout, skip: set[str] | None = None) -> None:
        self.feeder, self.limits, self.lay = feeder, limits, lay
        # ids that exist only in the joined network of several feeders; rows of nodes and sections carry no prefix
        self.skip = {i for s in skip or () for i in (s, s.removeprefix("node:").removeprefix("section:"))}
        self.docs: dict[str, dict[str, Any]] = {}

    def add(self, engine: Engine, snap: Snapshot, level: float, case: str) -> None:
        """Call right after the solve of ``snap``, while the engine still holds it."""
        if not snap.converged:
            return
        for kind, rows in build(engine, self.feeder, snap, self.limits, self.lay).items():
            doc = self.docs.setdefault(
                f"{kind}@{level:g}", {"kind": kind, "level": level, "columns": list(COLUMNS[kind])}
            )
            doc[case] = [r for r in rows if r[0] not in self.skip]
            if self.lay.feeder_of:
                doc["feeder_of"] = self.lay.feeder_of


# ---------------------------------------------------------------------------------------------- reading
def _bare(ident: Any) -> str:
    return str(ident).strip().lower()


def _names(row: dict[str, Any]) -> set[str]:
    """Every way to name a row: its id, the id without its type prefix, its label or customer."""
    ident = _bare(row["id"])
    out = {ident, ident.split(":", 1)[-1]}
    return out | {_bare(row[k]) for k in ("label", "customer") if row.get(k)}


def _wanted(ident: str) -> str:
    low = _bare(ident)
    return low.split(":", 1)[1] if low.startswith(("section:", "node:")) else low


def _as_rows(doc: dict[str, Any], case: str) -> list[dict[str, Any]]:
    return [dict(zip(doc["columns"], r, strict=True)) for r in doc.get(case) or []]


def _pf(kw: float, kvar: float) -> float | None:
    """Power factor of a flow; None for the charging current of a part without load, which would rank as the worst."""
    return power_factor(kw, kvar) if abs(kw) >= NO_FLOW_KW else None


def query(
    doc: dict[str, Any],
    *,
    case: str | None = None,
    sort: str | None = None,
    order: str | None = None,
    top: int = 10,
    ids: list[str] | None = None,
    where: dict[str, Any] | None = None,
    at_least: float | None = None,
    at_most: float | None = None,
) -> dict[str, Any]:
    """Rows of one stored table. ``case``: ``base``, ``scenario`` (default when there is one) or ``change`` (scenario
    minus base of the sort column, largest change first). ``at_least`` / ``at_most`` limit the sort column (its change
    with ``case=change``); ``where`` keeps rows with these column values; ``ids`` keeps named rows. ``matched`` counts
    every row that fits, ``totals`` and ``stats`` cover all of them, ``rows`` holds the first ``top``. With a limit,
    ``range`` holds the lowest and highest value before it was applied."""
    kind = doc["kind"]
    cols = COLUMNS[kind]
    case = case or ("scenario" if "scenario" in doc else "base")
    if case not in ("base", "scenario", "change"):
        raise InvalidRequest("case is base, scenario or change")
    need = ("base", "scenario") if case == "change" else (case,)
    if missing := [c for c in need if c not in doc]:
        raise InvalidRequest(
            f"This study has no {missing[0]} case: {'it is not a what-if' if missing[0] == 'scenario' else 'no result'}"
        )
    sort = sort or DEFAULT_SORT[kind]
    if sort not in cols:
        raise InvalidRequest(f"{kind} have no column {sort!r}", {"columns": list(cols)})
    if order not in (None, "asc", "desc"):
        raise InvalidRequest("order is asc or desc")
    numeric = cols[sort][0] is not None or sort in ("sections", "load_points")
    if case == "change" and not numeric:
        raise InvalidRequest(f"{sort} is not a number, so it has no change to rank by")
    rows = _as_rows(doc, "scenario" if case == "change" else case)
    total = len(rows)

    by = sort
    if case == "change":
        before = {r["id"]: r.get(sort) for r in _as_rows(doc, "base")}
        by = "change"
        for r in rows:
            was, now = before.get(r["id"]), r.get(sort)
            r["before"] = was
            r["change"] = round(now - was, 5) if was is not None and now is not None else None

    not_found: list[str] = []
    if ids:
        keep: dict[str, dict[str, Any]] = {}
        for ident in ids:
            want = _wanted(ident)
            hits = [r for r in rows if want in _names(r)]
            if not hits:
                not_found.append(ident)
            keep.update({r["id"]: r for r in hits})
        rows = list(keep.values())
    for name, value in (where or {}).items():
        if name not in cols:
            raise InvalidRequest(f"{kind} have no column {name!r}", {"columns": list(cols)})
        want = _wanted(str(value))
        rows = [r for r in rows if _bare(r.get(name)) in (want, _bare(value))]
    limited = at_least is not None or at_most is not None
    before_limit = [float(r[by]) for r in rows if isinstance(r.get(by), (int, float))] if limited else []
    if at_least is not None:
        rows = [r for r in rows if isinstance(r.get(by), (int, float)) and r[by] >= at_least]
    if at_most is not None:
        rows = [r for r in rows if isinstance(r.get(by), (int, float)) and r[by] <= at_most]

    if order is None:
        order = "asc" if sort in LOW_FIRST and case != "change" else "desc"
    known = [r for r in rows if r.get(by) is not None]
    if case == "change" and order == "desc":
        known.sort(key=lambda r: (-abs(r[by]), str(r["id"])))
    else:
        known.sort(key=lambda r: str(r["id"]))
        known.sort(key=lambda r: r[by], reverse=order == "desc")
    ranked = known + [r for r in rows if r.get(by) is None]
    values = [float(r[by]) for r in known if isinstance(r[by], (int, float)) and not isinstance(r[by], bool)]
    out: dict[str, Any] = {
        "kind": kind,
        "level": doc["level"],
        "case": case,
        "sort": sort,
        "order": order,
        "unit": cols[sort][1],
        "total": total,
        "matched": len(rows),
        "rows": [
            {k: v for k, v in r.items() if v is not None or k in (by, sort)}
            for r in ranked[: max(1, min(top, MAX_TOP))]
        ],
        "totals": {c: round(sum(r.get(c) or 0.0 for r in rows), 3) for c in SUMS[kind]},
    }
    if before_limit:
        out["range"] = {"min": min(before_limit), "max": max(before_limit)}
    if doc.get("feeder_of"):
        prefix = {"sections": "section:", "nodes": "node:", "laterals": "section:"}.get(kind, "")
        for r in out["rows"]:
            code = doc["feeder_of"].get(f"{prefix}{r['id']}")
            if kind == "laterals" and r["type"] == "main":
                code = str(r["id"]).removeprefix(f"{MAIN}:")
            if code:
                r["feeder"] = code
    if values and numeric:
        out["stats"] = {
            "min": round(min(values), 5),
            "max": round(max(values), 5),
            "mean": round(sum(values) / len(values), 5),
        }
    if not_found:
        out["not_found"] = not_found
    return out


def missing_tables(study_id: str) -> NotFound:
    return NotFound(
        f"Study {study_id} has no results table: it was stored before tables existed, or its solve did not converge. "
        "Run the study again"
    )


__all__ = ["COLUMNS", "KINDS", "Layout", "Recorder", "build", "layout", "missing_tables", "query"]
