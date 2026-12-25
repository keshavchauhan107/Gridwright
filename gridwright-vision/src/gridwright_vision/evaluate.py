"""Accuracy of a predicted network against a golden one (ids differ, so structure is compared).

* element F1: multiset of device kinds (``breaker``, ``switch:open``, ``transformer``, ...) plus the source;
* connection F1: multiset of (kind, kind) pairs of elements sharing an electrical node, which measures wiring;
* isomorphic: Weisfeiler-Lehman hashes of the element/node graph match (the whole network is right).

The SLD document of a drawing is checked against its own network (``check_sld``): it must be valid, its
connectivity (re-derived from the document alone) must give the same graph as the network, and its pins must
lie on the drawn terminal points (overlay error, prepared-image pixels).
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from typing import Any


def _kind(dev: dict[str, Any]) -> str:
    t = dev["type"]
    return f"{t}:open" if dev.get("state") == "open" else t


def graph(network: dict[str, Any], conductors: bool = True) -> tuple[dict[str, str], dict[str, set[str]]]:
    """Elements (id -> kind) and electrical nodes (id -> element ids). Sections without devices are wire.

    A section carrying several devices (a fuse at its from-end, a transformer at its to-end) is a chain of them in
    that order. With ``conductors=False`` cables and overhead lines are wire as well: a single-line diagram draws
    them as its wires, so a network read from a drawing has none.
    """
    parent: dict[str, str] = {}

    def find(a: str) -> str:
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    order = {"from": 0, "body": 1, "to": 2}
    by_section: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in network.get("devices", []):
        if conductors or d["type"] not in ("cable", "overhead_line"):
            by_section[d["section_id"]].append(d)
    elements: dict[str, str] = {}
    ends: dict[str, list[str]] = {}
    for s in network.get("sections", []):
        devs = sorted(by_section.get(s["id"], []), key=lambda d: order.get(d.get("location") or "body", 1))
        if not devs:
            parent[find(s["from_node"])] = find(s["to_node"])
            continue
        chain = [s["from_node"], *(f"{s['id']}#{i}" for i in range(1, len(devs))), s["to_node"]]
        for i, dev in enumerate(devs):
            eid = f"{dev['type']}#{dev['id']}"
            elements[eid] = _kind(dev)
            ends[eid] = [chain[i], chain[i + 1]]
    if network.get("source"):
        elements["source"] = "source"
        ends["source"] = [network["source"]["node_id"]]
    nodes: dict[str, set[str]] = defaultdict(set)
    for eid, ns in ends.items():
        for n in ns:
            nodes[find(n)].add(eid)
    # a node only one element touches is that element's own end (load point, open end): not a connection
    return elements, {k: v for k, v in nodes.items() if len(v) > 1}


def _f1(pred: Counter, gold: Counter) -> dict[str, float]:
    tp = sum((pred & gold).values())
    p = tp / max(1, sum(pred.values()))
    r = tp / max(1, sum(gold.values()))
    return {"precision": round(p, 3), "recall": round(r, 3), "f1": round(2 * p * r / (p + r), 3) if p + r else 0.0}


def _pairs(elements: dict[str, str], nodes: dict[str, set[str]]) -> Counter:
    c: Counter = Counter()
    for members in nodes.values():
        kinds = Counter(elements[e] for e in members)
        keys = sorted(kinds)
        for i, a in enumerate(keys):
            if kinds[a] > 1:
                c[(a, a)] += kinds[a] * (kinds[a] - 1) // 2
            for b in keys[i + 1 :]:
                c[(a, b)] += kinds[a] * kinds[b]
    return c


def _wl(elements: dict[str, str], nodes: dict[str, set[str]], rounds: int = 4) -> str:
    lab = {e: k for e, k in elements.items()}
    nlab = {n: "node" for n in nodes}
    e_nodes: dict[str, list[str]] = defaultdict(list)
    for n, members in nodes.items():
        for e in members:
            e_nodes[e].append(n)
    for _ in range(rounds):
        nlab = {n: hashlib.sha1((nlab[n] + "|" + ",".join(sorted(lab[e] for e in m))).encode()).hexdigest()[:12]
                for n, m in nodes.items()}  # fmt: skip
        lab = {e: hashlib.sha1((lab[e] + "|" + ",".join(sorted(nlab[n] for n in e_nodes[e]))).encode()).hexdigest()[:12]
               for e in elements}  # fmt: skip
    return hashlib.sha1(",".join(sorted(lab.values()) + sorted(nlab.values())).encode()).hexdigest()


def sld_graph(doc: dict[str, Any], network: dict[str, Any] | None = None) -> tuple[dict[str, str], dict[str, set[str]]]:
    """The same graph as ``graph`` gives for a network, re-derived from an SLD document alone.

    Wire ends are merged with union-find. A symbol the platform maps to a device is an element of that device's
    kind on the sets of its pins; any other symbol is drawing-only and passes through (its pins are one set). A
    wire between the anchors of two different network nodes is a conductor (cable or line: the type comes from
    the section's device in ``network`` when given).
    """
    from gridwright_vision.sld import MAPPED, pins

    parent: dict[str, str] = {}

    def find(a: str) -> str:
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    node_of = {a["id"]: a["ref"] for a in [*doc.get("buses", []), *doc.get("junctions", [])] if a.get("ref")}
    conductor_type = {}
    for d in (network or {}).get("devices", []):
        if d["type"] in ("cable", "overhead_line"):
            conductor_type[f"section:{d['section_id']}"] = d["type"]
    elements: dict[str, str] = {}
    ends: dict[str, list[str]] = {}
    for w in doc.get("wires", []):
        a, b = w["ends"]
        if a in node_of and b in node_of and node_of[a] != node_of[b] and w.get("ref"):
            elements[f"wire#{w['id']}"] = conductor_type.get(w["ref"], "conductor")
            ends[f"wire#{w['id']}"] = [a, b]
        else:
            parent[find(a)] = find(b)
    for e in doc.get("elements", []):
        names = [f"{e['id']}.{p}" for p in pins(e["kind"])]
        kind = MAPPED.get(e["kind"])
        if kind is None:  # drawing-only: transparent
            for n in names[1:]:
                parent[find(n)] = find(names[0])
            continue
        state = e.get("state") or {}
        elements[e["id"]] = f"{kind}:open" if state.get("open") or state.get("blown") else kind
        wired = [n for n in names if n in parent]
        ends[e["id"]] = wired or names[:1]
    nodes: dict[str, set[str]] = defaultdict(set)
    for eid, ns in ends.items():
        for n in ns:
            nodes[find(n)].add(eid)
    return elements, {k: v for k, v in nodes.items() if len(v) > 1}


def check_sld(doc: dict[str, Any], network: dict[str, Any], diagram: Any = None) -> dict[str, Any]:
    """Validity, consistency with the network and (given the diagram the drawing was read into) overlay error."""
    from gridwright_vision.sld import drawn_pins, overlay_error, validate_sld

    errors = validate_sld(doc, network)
    c = compare_graphs(sld_graph(doc, network), graph(network))
    out = {
        "valid": not errors,
        "errors": errors,
        "consistent": c["isomorphic"],
        "elements_f1": c["elements"]["f1"],
        "connections_f1": c["connections"]["f1"],
        "missing": c["missing"],
        "extra": c["extra"],
        "drawing_only": sum(1 for e in doc.get("elements", []) if not e.get("ref")),
    }
    if diagram is not None:
        out["overlay"] = overlay_error(doc, drawn_pins(network, diagram))
    return out


def compare(pred: dict[str, Any], gold: dict[str, Any]) -> dict[str, Any]:
    """Compare two networks. When the read network has no conductor devices (it came from a drawing whose lines
    are plain wires), the gold network's cables and lines count as wire too."""
    conductors = any(d["type"] in ("cable", "overhead_line") for d in pred.get("devices", []))
    out = compare_graphs(graph(pred, conductors), graph(gold, conductors))
    out["conductors_compared"] = conductors
    return out


def compare_graphs(pred: tuple[dict[str, str], dict[str, set[str]]],
                   gold: tuple[dict[str, str], dict[str, set[str]]]) -> dict[str, Any]:  # fmt: skip
    pe, pn = pred
    ge, gn = gold
    return {
        "elements": _f1(Counter(pe.values()), Counter(ge.values())),
        "connections": _f1(_pairs(pe, pn), _pairs(ge, gn)),
        "isomorphic": _wl(pe, pn) == _wl(ge, gn),
        "counts": {"pred_elements": len(pe), "gold_elements": len(ge), "pred_nodes": len(pn), "gold_nodes": len(gn)},
        "missing": dict(Counter(ge.values()) - Counter(pe.values())),
        "extra": dict(Counter(pe.values()) - Counter(ge.values())),
    }


def summarise(results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if not results:
        return {}
    n = len(results)
    out: dict[str, Any] = {
        "drawings": n,
        "element_f1": round(sum(r["elements"]["f1"] for r in results.values()) / n, 3),
        "connection_f1": round(sum(r["connections"]["f1"] for r in results.values()) / n, 3),
        "isomorphic": f"{sum(1 for r in results.values() if r['isomorphic'])}/{n}",
    }
    out.update(summarise_sld([r["sld"] for r in results.values() if r.get("sld")]))
    return out


def summarise_sld(checks: list[dict[str, Any]]) -> dict[str, Any]:
    """Summary of ``check_sld`` results: how many documents are valid and say what their network says, and how
    far the pins are from the drawn terminals (mean over all pins, and the worst pin)."""
    if not checks:
        return {}
    m = len(checks)
    out: dict[str, Any] = {
        "sld_documents": m,
        "sld_valid": f"{sum(1 for c in checks if c['valid'])}/{m}",
        "sld_consistent": f"{sum(1 for c in checks if c['consistent'])}/{m}",
        "sld_drawing_only_symbols": sum(c.get("drawing_only", 0) for c in checks),
    }
    overlays = [c["overlay"] for c in checks if c.get("overlay") and c["overlay"]["pins"]]
    if overlays:
        pins = sum(o["pins"] for o in overlays)
        out["sld_overlay_pins"] = pins
        out["sld_overlay_mean_px"] = round(sum(o["mean_px"] * o["pins"] for o in overlays) / pins, 2)
        out["sld_overlay_max_px"] = max(o["max_px"] for o in overlays)
    return out
