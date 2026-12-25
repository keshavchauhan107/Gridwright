"""A read SLD document against the drawn one: how much of the drawing is reproduced.

The network comparison in ``evaluate.py`` looks at device kinds only. A drawing made by the platform also says
which device is which (names), what is written beside it (parameters) and which pin every wire is on, so the read
document is compared with the document the drawing was made from:

* ``kinds``: symbols by kind; ``names``: by (kind, name); ``params``: by (kind, name, parameter, value) for the
  parameters the catalogue writes on the canvas; ``states``: by (kind, name, open);
* ``wiring``: (kind, pin) pairs sharing a piece of connected wire;
* ``topology_exact``: the whole symbol/wire graph is the same (kinds, pins, busbars);
* ``exact``: the same graph with every name, and every written parameter: the drawing is reproduced;
* ``exact_with_state``: and every open/closed state too.

Ids, refs and joints that are not visible (two wires meeting in a straight line) do not count.
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from typing import Any

from gridwright_vision.sld import pins, symbols


def _f1(pred: Counter, gold: Counter) -> dict[str, float]:
    tp = sum((pred & gold).values())
    if not pred and not gold:
        return {"precision": 1.0, "recall": 1.0, "f1": 1.0}
    p = tp / max(1, sum(pred.values()))
    r = tp / max(1, sum(gold.values()))
    return {"precision": round(p, 4), "recall": round(r, 4), "f1": round(2 * p * r / (p + r), 4) if p + r else 0.0}


def drawn_graph(doc: dict[str, Any], as_drawn: bool = False) -> tuple[dict[str, dict[str, Any]], dict[str, set[tuple[str, str]]], dict[str, int]]:
    """Every symbol (kind, name, open, parameters) and every piece of connected wire with the (symbol, pin) ends
    and the number of busbars on it. ``as_drawn``: the name is what the editor writes beside the symbol (its id
    when it has no name), and parameters count only when the document's label mode shows them."""
    mode = (doc.get("meta") or {}).get("labelMode") or "all"
    parent: dict[str, str] = {}

    def find(a: str) -> str:
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for w in doc.get("wires", []):
        a, b = w["ends"]
        parent[find(a)] = find(b)
    elements: dict[str, dict[str, Any]] = {}
    nets: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for e in doc.get("elements", []):
        state = e.get("state") or {}
        elements[e["id"]] = {
            "kind": e["kind"],
            "name": " ".join(str(e.get("name") or (e["id"] if as_drawn else "")).split()),
            "open": bool(state.get("open") or state.get("blown")),
            "params": {} if as_drawn and mode != "all" else {k: v for k, v in (e.get("params") or {}).items() if v is not None},
        }
        for pin in pins(e["kind"]):
            key = f"{e['id']}.{pin}"
            if key in parent:
                nets[find(key)].add((e["id"], pin))
    buses: dict[str, int] = defaultdict(int)
    for b in doc.get("buses", []):
        if b["id"] in parent:
            buses[find(b["id"])] += 1
    return elements, dict(nets), dict(buses)


def _h(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:16]


def _wl(elements: dict[str, dict[str, Any]], nets: dict[str, set[tuple[str, str]]], buses: dict[str, int],
        label, rounds: int = 4) -> str:  # fmt: skip
    """Weisfeiler-Lehman hash of the drawn graph; ``label(symbol)`` is what must agree per symbol. Pins count: a
    transformer wired the other way round is a different drawing."""
    lab = {e: label(v) for e, v in elements.items()}
    nlab = {n: f"bus{buses.get(n, 0)}" for n in nets}
    e_nets: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for n, members in nets.items():
        for e, pin in members:
            e_nets[e].append((pin, n))
    for _ in range(rounds):
        nlab = {n: _h(nlab[n] + "|" + ",".join(sorted(f"{lab[e]}@{pin}" for e, pin in m))) for n, m in nets.items()}
        lab = {e: _h(lab[e] + "|" + ",".join(sorted(f"{pin}>{nlab[n]}" for pin, n in e_nets[e]))) for e in elements}
    return _h(",".join(sorted(lab.values()) + sorted(nlab.values())))


def _param_text(v: Any) -> str:
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, int | float):
        return f"{float(v):g}"
    return " ".join(str(v).split())


def _shown(v: dict[str, Any]) -> list[tuple[str, str]]:
    on_canvas = {p["name"] for p in (symbols().get(v["kind"], {}).get("params") or []) if p.get("showOnCanvas")}
    return [(k, _param_text(x)) for k, x in v["params"].items() if k in on_canvas]


def _pairs(elements: dict[str, dict[str, Any]], nets: dict[str, set[tuple[str, str]]]) -> Counter:
    c: Counter = Counter()
    for members in nets.values():
        kinds = Counter((elements[e]["kind"], pin) for e, pin in members)
        keys = sorted(kinds)
        for i, a in enumerate(keys):  # counted by kind, so a busbar with 300 taps stays cheap
            if kinds[a] > 1:
                c[(a, a)] += kinds[a] * (kinds[a] - 1) // 2
            for b in keys[i + 1 :]:
                c[(a, b)] += kinds[a] * kinds[b]
    return c


def compare_documents(pred: dict[str, Any], gold: dict[str, Any]) -> dict[str, Any]:
    # both as a reader sees them: an unnamed symbol shows its id, hidden parameters are not on the drawing
    pe, pn, pb = drawn_graph(pred, as_drawn=True)
    ge, gn, gb = drawn_graph(gold, as_drawn=True)

    def named(v: dict[str, Any]) -> tuple[str, str]:
        return (v["kind"], v["name"])

    kinds = _f1(Counter(v["kind"] for v in pe.values()), Counter(v["kind"] for v in ge.values()))
    names = _f1(Counter(map(named, pe.values())), Counter(map(named, ge.values())))
    states = _f1(Counter((*named(v), v["open"]) for v in pe.values()), Counter((*named(v), v["open"]) for v in ge.values()))
    params = _f1(Counter((*named(v), *p) for v in pe.values() for p in _shown(v)),
                 Counter((*named(v), *p) for v in ge.values() for p in _shown(v)))  # fmt: skip
    wiring = _f1(_pairs(pe, pn), _pairs(ge, gn))
    same_buses = len(pred.get("buses", [])) == len(gold.get("buses", []))
    topo = same_buses and _wl(pe, pn, pb, lambda v: v["kind"]) == _wl(ge, gn, gb, lambda v: v["kind"])
    with_names = same_buses and _wl(pe, pn, pb, lambda v: "|".join(named(v))) == _wl(ge, gn, gb, lambda v: "|".join(named(v)))
    with_state = with_names and _wl(pe, pn, pb, lambda v: f"{v['kind']}|{v['name']}|{v['open']}") == _wl(
        ge, gn, gb, lambda v: f"{v['kind']}|{v['name']}|{v['open']}")  # fmt: skip
    missing = Counter(map(named, ge.values())) - Counter(map(named, pe.values()))
    extra = Counter(map(named, pe.values())) - Counter(map(named, ge.values()))
    return {
        "kinds": kinds, "names": names, "params": params, "states": states, "wiring": wiring,
        "busbars": {"pred": len(pred.get("buses", [])), "gold": len(gold.get("buses", []))},
        "topology_exact": topo,
        "exact": with_names and params["f1"] == 1.0,
        "exact_with_state": with_state and params["f1"] == 1.0,
        "counts": {"pred_symbols": len(pe), "gold_symbols": len(ge), "gold_open": sum(1 for v in ge.values() if v["open"])},
        "missing": [f"{k}: {n}" for (k, n) in list(missing)[:12]],
        "extra": [f"{k}: {n}" for (k, n) in list(extra)[:12]],
    }  # fmt: skip


def summarise_drawn(results: list[dict[str, Any]]) -> dict[str, Any]:
    if not results:
        return {}
    n = len(results)
    total = sum(r["counts"]["gold_symbols"] for r in results)

    def mean(key: str) -> float:
        return round(sum(r[key]["f1"] for r in results) / n, 4)

    def weighted(key: str) -> float:  # by symbol count: large feeders weigh more
        return round(sum(r[key]["f1"] * r["counts"]["gold_symbols"] for r in results) / max(1, total), 4)

    return {
        "drawings": n,
        "gold_symbols": total,
        "gold_open_devices": sum(r["counts"]["gold_open"] for r in results),
        "kind_f1": mean("kinds"), "name_f1": mean("names"), "param_f1": mean("params"), "state_f1": mean("states"),
        "wiring_f1": mean("wiring"),
        "kind_f1_by_symbol": weighted("kinds"), "name_f1_by_symbol": weighted("names"),
        "param_f1_by_symbol": weighted("params"), "wiring_f1_by_symbol": weighted("wiring"),
        "topology_exact": f"{sum(1 for r in results if r['topology_exact'])}/{n}",
        "exact": f"{sum(1 for r in results if r['exact'])}/{n}",
        "exact_with_state": f"{sum(1 for r in results if r['exact_with_state'])}/{n}",
    }  # fmt: skip
