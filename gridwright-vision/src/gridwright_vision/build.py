"""Diagram -> FeederNetwork JSON (docs/nahb-schema/network.schema.json). Pure and deterministic.

Same conventions as Gridwright's sketch importer (backend gridwright/sketch/interpret.py) and CYME:
nets become nodes; two-terminal equipment becomes a section carrying one device, oriented from the source
(breadth first): switching devices at the from-end, transformers at the to-end, conductors in the body with
their length. Loads, capacitors and generators hang on a short section of their own. An RMU is a bus node with
one switch section per way. Nothing that was not drawn is added.

``attributes`` of every device record the drawing evidence: ``sld_class``, ``cim_type``, ``confidence``,
``marks`` and the parsed ratings, so a reviewer (or the platform) can trace each element to the sketch.
The network carries no drawing positions (schema 1.1): where each node was drawn is returned in ``points``
(prepared-image pixels) and becomes the single-line diagram document (``sld.py``, sld.schema.json).
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any

from gridwright_vision import catalogue
from gridwright_vision.diagram import Component, Diagram, Issue, box_center

_PREFIX = {
    "breaker": "CB", "switch": "SW", "fuse": "FU", "recloser": "RC", "sectionalizer": "SC",
    "transformer": "DT", "spot_load": "LD", "shunt_capacitor": "CP",
}  # fmt: skip
_PLATFORM_CIM = {
    "breaker": "Breaker", "switch": "LoadBreakSwitch", "fuse": "Fuse", "recloser": "Recloser",
    "sectionalizer": "Sectionaliser", "transformer": "PowerTransformer", "cable": "ACLineSegment",
    "overhead_line": "ACLineSegment", "spot_load": "EnergyConsumer", "shunt_capacitor": "LinearShuntCompensator",
}  # fmt: skip
SWITCHING = {"breaker", "switch", "fuse", "recloser", "sectionalizer"}
CONDUCTORS = {"cable", "overhead_line"}


def build_network(
    d: Diagram, *, feeder_code: str = "SLD", default_kv: float = 11.0, points: dict[str, Any] | None = None
) -> tuple[dict[str, Any], list[str]]:
    """(network, assumptions); ``points`` (if given) receives node id -> drawn position (image pixels)."""
    code = feeder_code
    notes: list[str] = []
    nets = {n.id: n for n in d.nets}
    nodes: dict[str, dict[str, Any]] = {}
    sections: list[dict[str, Any]] = []
    devices: list[dict[str, Any]] = []
    loads: list[dict[str, Any]] = []
    counters: dict[str, int] = defaultdict(int)

    def nid(net: str) -> str:
        return f"{code}:{net}"

    drawn: dict[str, Any] = {} if points is None else points

    def add_node(node_id: str, point=None, label: str | None = None) -> str:
        if node_id not in nodes:
            nodes[node_id] = {"id": node_id, "label": label}
            if point is not None:
                drawn[node_id] = (float(point[0]), float(point[1]))
        elif label and not nodes[node_id]["label"]:
            nodes[node_id]["label"] = label
        return node_id

    def next_id(kind: str) -> str:
        counters[kind] += 1
        return f"{code}:{kind}{counters[kind]}"

    for n in d.nets:
        label = n.label or ("BUS" if n.is_busbar else None)
        add_node(nid(n.id), n.point, label)

    # classify components
    series: list[tuple[str, str, Component, str, int | None]] = []  # a, b, comp, platform type, rmu way
    shunts: list[tuple[str, Component, str]] = []
    sources: list[tuple[Component, str]] = []
    for c in d.components:
        sym = catalogue.get(c.cls)
        if sym is None or sym.model in ("none", "bus"):
            continue
        terms = list(c.terminals)
        centre = box_center(c.box) if c.box else None
        for i, t in enumerate(terms):  # open ends get a node of their own
            if t is None:
                p = None
                if c.box:
                    b = c.box
                    vertical = (b[3] - b[1]) >= (b[2] - b[0])
                    p = ((b[0] + b[2]) / 2, b[1] if i == 0 else b[3]) if vertical else (b[0] if i == 0 else b[2], (b[1] + b[3]) / 2)
                terms[i] = add_node(f"{code}:{c.id}.T{i}", p)
            else:
                terms[i] = nid(t)
        if sym.model == "source":
            if terms:
                sources.append((c, terms[0]))
        elif sym.model == "rmu":
            bus = add_node(f"{code}:{c.id}.bus", centre, f"{c.name or 'RMU'} bus")
            for k, t in enumerate(terms, start=1):
                series.append((bus, t, c, "switch", k))
        elif sym.terminals == 2:
            if len(terms) < 2:
                terms += [add_node(f"{code}:{c.id}.T{i}", centre) for i in range(len(terms), 2)]
            if terms[0] == terms[1]:
                terms[1] = add_node(f"{code}:{c.id}.T1", centre)
                notes.append(f"{c.id}: both ends were on one wire; second end left open")
            series.append((terms[0], terms[1], c, sym.model, None))
        elif sym.terminals == 1:
            if not terms:
                terms = [add_node(f"{code}:{c.id}.T0", centre)]
            shunts.append((terms[0], c, sym.model))

    # head
    kv_all = [k for k in d.voltages_kv if k] + [n.kv for n in d.nets if n.kv]
    if sources:
        head_comp, head = sources[0]
        if len(sources) > 1:
            notes.append(f"{len(sources)} sources drawn; {head_comp.name or head_comp.id} is the feeder head")
        kv = head_comp.ratings.get("kv") or (max(kv_all) if kv_all else default_kv)
        nodes[head]["label"] = nodes[head]["label"] or head_comp.name or "SOURCE"
        source = {"id": f"{code}:SOURCE", "node_id": head, "kvll": float(kv)}
    else:
        buses = [n for n in d.nets if n.is_busbar]
        if buses:
            top = max(buses, key=lambda n: ((n.kv or 0), -(n.point[1] if n.point else 0)))
            head = nid(top.id)
            notes.append(f"No source drawn: busbar {top.label or top.id} is taken as the feeder head")
        elif nodes:
            head = min(nodes, key=lambda k: drawn.get(k, (0, 1e9))[1])
            notes.append("No source or busbar drawn: the topmost node is taken as the feeder head")
        else:
            head = add_node(f"{code}:HEAD")
        source = None

    # orientation from the head
    adj: dict[str, list[int]] = defaultdict(list)
    for i, (a, b, *_rest) in enumerate(series):
        adj[a].append(i)
        adj[b].append(i)
    for n, c, _ in shunts:
        adj.setdefault(n, [])
    oriented: dict[int, tuple[str, str]] = {}
    seen, queue = {head}, deque([head])
    while queue:
        cur = queue.popleft()
        for i in adj.get(cur, []):
            if i in oriented:
                continue
            a, b = series[i][0], series[i][1]
            other = b if a == cur else a
            oriented[i] = (cur, other)
            if other not in seen:
                seen.add(other)
                queue.append(other)
    islands = [series[i][2].id for i in range(len(series)) if i not in oriented]
    islands += [c.id for n, c, _ in shunts if n not in seen]
    if islands:
        d.issues.append(Issue("island", f"{len(islands)} element(s) not connected to the head: {', '.join(islands[:12])}",
                              refs=islands, severity="warning"))  # fmt: skip

    def attrs(c: Component, platform: str) -> dict[str, Any]:
        sym = catalogue.SYMBOLS[c.cls]
        out: dict[str, Any] = {"sld_class": c.cls, "confidence": c.confidence, "marks": c.marks, "evidence": c.evidence,
                               "component": c.id}  # fmt: skip
        if sym.cim_class != _PLATFORM_CIM.get(platform):
            out["cim_type"] = sym.cim_class
        if c.text:
            out["text"] = c.text
        out.update({k: v for k, v in c.ratings.items() if k != "normally_open"})
        return out

    for i, (a, b, c, platform, way) in enumerate(series):
        frm, to = oriented.get(i, (a, b))
        phase = "A" if c.ratings.get("phases") == 1 else "ABC"
        sid = next_id("S")
        sections.append({"id": sid, "from_node": frm, "to_node": to, "phase": phase})
        at = attrs(c, platform)
        label = (f"{c.name or c.id} way {way}" if way else c.name) or None
        if way:
            at["rmu_way"] = way
        if platform in CONDUCTORS:
            length = c.ratings.get("length_m")
            devices.append({"id": sid, "type": platform, "section_id": sid, "location": "body",
                            "length_m": float(length) if length is not None else None, "label": label,
                            "attributes": at})  # fmt: skip
            continue
        is_open = bool(c.normally_open) and platform in SWITCHING
        dev: dict[str, Any] = {
            "id": next_id(_PREFIX[platform]),
            "type": platform,
            "section_id": sid,
            "location": "to" if platform == "transformer" else "from",
            "state": "open" if is_open else "closed",
            "label": label,
            "attributes": at,
        }
        if platform in SWITCHING:
            dev["phase"] = "NONE" if is_open else phase
        devices.append(dev)

    for at_node, c, platform in shunts:
        centre = box_center(c.box) if c.box else None
        own = add_node(f"{code}:{c.id}.n", centre, c.name)
        sid = next_id("S")
        sections.append({"id": sid, "from_node": at_node, "to_node": own, "phase": "ABC"})
        at = attrs(c, "shunt_capacitor" if platform == "shunt_capacitor" else "spot_load")
        if platform == "shunt_capacitor":
            devices.append({"id": next_id("CP"), "type": "shunt_capacitor", "section_id": sid, "location": "to",
                            "label": c.name, "attributes": at})  # fmt: skip
            continue
        if platform == "generator":
            at["der"] = {"type": "generator", "kva": c.ratings.get("kva")}
        dev_id = next_id("LD")
        devices.append({"id": dev_id, "type": "spot_load", "section_id": sid, "location": "body", "phase": "ABC",
                        "label": c.name, "attributes": at})  # fmt: skip
        if platform == "spot_load":
            kva = c.ratings.get("kva") or (round(c.ratings["kw"] / 0.9, 2) if c.ratings.get("kw") else 0.0)
            if not kva:
                notes.append(f"{c.id}: load without a written rating (kva 0)")
            loads.append({"device_id": dev_id, "customer_id": f"{dev_id}-C1", "consumer_class": "MIX",
                          "kva": float(kva), "power_factor_pct": 95.0, "phase": "ABC"})  # fmt: skip

    used_nodes = {head} | {s["from_node"] for s in sections} | {s["to_node"] for s in sections}
    network: dict[str, Any] = {
        "feeder_code": code,
        "head_node_id": head,
        "source": source,
        "nodes": [n for k, n in nodes.items() if k in used_nodes],
        "sections": sections,
        "devices": devices,
        "loads": loads,
    }
    return network, notes
