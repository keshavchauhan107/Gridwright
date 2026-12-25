"""Fusion: mark readings + traced wires -> Diagram (components with terminals on nets).

* Components come from symbol marks; a mark holding several symbols in a row is split at its thinnest necks.
* Terminals come from where wires reach the symbol: two-terminal symbols get the wires on opposite sides of their
  main axis; one-terminal symbols all their wires; busbars and RMUs any number.
* Pass-through symbols (CT) and busbar symbols join their wires into one net. The two sides of a CT stay known
  as *pieces* of that net, and symbols the network has no device for are kept as ``Diagram.extras``, so the SLD
  document can draw them where they are.
* The model's wiring claims cross-check the traced wires. Where tracing left a terminal open and the model
  (by majority) says it is wired to a neighbour, the link is added as a proposal with lower confidence; other
  disagreements become issues. Geometry wins otherwise.
"""

from __future__ import annotations

from collections import defaultdict

import numpy as np

from gridwright_vision import catalogue
from gridwright_vision.diagram import Box, Component, Diagram, Issue, Net, Point, box_center
from gridwright_vision.image import Prepared
from gridwright_vision.ink import InkLayers, split_box
from gridwright_vision.ratings import parse
from gridwright_vision.recognise import Reading
from gridwright_vision.wires import Tracing, line_net, trace


class _UF:
    def __init__(self) -> None:
        self.p: dict[str, str] = {}

    def find(self, a: str) -> str:
        self.p.setdefault(a, a)
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[ra] = rb


def components_from_reading(prep: Prepared, layers: InkLayers, reading: Reading) -> tuple[list[Component], list[Box]]:
    """Components to trace around, and boxes to erase (writing, frames)."""
    comps: list[Component] = []
    erase: list[Box] = list(layers.text_boxes)
    for mark in layers.marks:
        if mark.kind != "symbol":
            continue
        mr = reading.marks.get(mark.id)
        if mr is None or mr.kind != "symbol":
            if mr is not None:
                erase.append(mark.box)
            continue
        boxes = split_box(layers.residual, mark.box, len(mr.symbols))
        if len(boxes) != len(mr.symbols):  # could not split: keep the main symbol for the whole box
            main = next((s for s in mr.symbols if catalogue.get(s.cls) and catalogue.SYMBOLS[s.cls].model != "none"),
                        mr.symbols[0])  # fmt: skip
            pairs = [(mark.box, main)]
        else:
            pairs = list(zip(boxes, mr.symbols, strict=True))
        for k, (box, sym) in enumerate(pairs):
            cid = f"M{mark.id}" if len(pairs) == 1 else f"M{mark.id}.{k + 1}"
            ratings = parse(" ".join(filter(None, [sym.name, sym.text])))
            comps.append(Component(
                id=cid, cls=sym.cls, box=box, name=sym.name, text=sym.text, ratings=ratings,
                normally_open=sym.normally_open or bool(ratings.get("normally_open")),
                confidence=mr.confidence, marks=[mark.id],
            ))  # fmt: skip
    return comps, erase


def _two_sides(atts: list[tuple[str, Point, bool]], b: Box) -> tuple[list[list[tuple[str, Point]]], int]:
    """Split the wires reaching a two-terminal symbol into its two ends.

    The axis is where the wires are furthest apart (not the box shape: a slanted isolator blade has a thin box
    whose wires both arrive on one edge). Wires are grouped per net, sorted along that axis and cut at the widest
    gap; a single net goes to the end it is nearer to.
    """
    per_net: dict[str, list[Point]] = defaultdict(list)
    for n, p, _ in atts:
        per_net[n].append(p)
    means = {n: (float(np.mean([p[0] for p in ps])), float(np.mean([p[1] for p in ps]))) for n, ps in per_net.items()}
    centre = box_center(b)
    if len(means) >= 2:
        xs = [m[0] for m in means.values()]
        ys = [m[1] for m in means.values()]
        axis = 1 if (max(ys) - min(ys)) >= (max(xs) - min(xs)) else 0
        order = sorted(means, key=lambda n: means[n][axis])
        gaps = [means[order[i + 1]][axis] - means[order[i]][axis] for i in range(len(order) - 1)]
        cut = int(np.argmax(gaps)) + 1
        first, second = set(order[:cut]), set(order[cut:])
    else:
        axis = 1 if (b[3] - b[1]) >= (b[2] - b[0]) else 0
        only = next(iter(means), None)
        first = {only} if only is not None and means[only][axis] < centre[axis] else set()
        second = set(means) - first
    groups: list[list[tuple[str, Point]]] = [[], []]
    for n, p, _ in atts:
        groups[0 if n in first else 1].append((n, p))
    return groups, axis


def assemble(prep: Prepared, layers: InkLayers, reading: Reading) -> tuple[Diagram, Tracing]:
    w, h = prep.size
    comps, erase = components_from_reading(prep, layers, reading)
    tracing = trace(prep.ink, prep.stroke, {c.id: c.box for c in comps if c.box}, erase)
    d = Diagram(width=w, height=h, title=reading.title, voltages_kv=list(reading.voltages_kv))
    d.issues += tracing.issues
    traced_paths = {net.id: net.paths for net in tracing.nets}
    uf = _UF()
    seg = _UF()  # as ``uf`` but not joined through a CT: the pieces of wire as drawn

    def join(a: str, b: str) -> None:
        uf.union(a, b)
        seg.union(a, b)

    through: dict[str, list[str | None]] = {}  # CT -> the traced net on each side
    net_pts: dict[str, list[Point]] = {n.id: list(n.points) for n in tracing.nets}
    attached: dict[str, list[tuple[str, Point, bool]]] = defaultdict(list)  # comp -> (net, point, bridged)
    for net in tracing.nets:
        uf.find(net.id)
        for a in net.attachments:
            attached[a.comp].append((net.id, a.point, a.bridged))

    # busbar lines
    bus_info: dict[str, tuple[str | None, float | None]] = {}
    bus_box: dict[str, Box] = {}
    for mark in layers.marks:
        lr = reading.lines.get(mark.id)
        if mark.kind == "line" and lr and lr.is_busbar:
            net = line_net(tracing, mark.box)
            if net is not None:
                bus_info[net.id] = (lr.label, lr.kv or parse(lr.label or "").get("kv"))
                bus_box[net.id] = mark.box

    # terminals
    term_side_pt: dict[tuple[str, int], Point] = {}
    for c in comps:
        sym = catalogue.get(c.cls)
        atts = attached.get(c.id, [])
        nets = list(dict.fromkeys(n for n, _, _ in atts))
        if any(b for _, _, b in atts):
            c.confidence = round(c.confidence * 0.9, 3)
        if sym is None:  # unknown symbol: pass the line through so connectivity survives, flag it
            for n in nets[1:]:
                join(n, nets[0])
            c.terminals = [nets[0]] if nets else []
            d.issues.append(Issue("unknown_symbol", f"{c.id}: symbol not identified; its wires are joined",
                                  refs=[c.id], severity="error"))  # fmt: skip
            continue
        if sym.model == "bus":
            for n in nets[1:]:
                join(n, nets[0])
            if nets:
                bus_info.setdefault(nets[0], (c.name or c.text or None, c.ratings.get("kv")))
                if c.box:
                    bus_box.setdefault(nets[0], c.box)
            c.terminals = [nets[0]] if nets else []
            continue
        if sym.terminals == 0:  # RMU: one way per wire
            c.terminals = nets
            c.terminal_points = [tuple(np.mean([p for m, p, _ in atts if m == n], axis=0)) for n in nets]  # type: ignore[misc]
            continue
        if sym.terminals == 1:
            for n in nets[1:]:
                join(n, nets[0])
            if len(nets) > 1:
                d.issues.append(Issue("joined_at_symbol", f"{c.id} ({c.cls}) has {len(nets)} wires; joined as one",
                                      refs=[c.id], severity="info"))  # fmt: skip
            c.terminals = [nets[0] if nets else None]
            own = [p for n, p, _ in atts if nets and n == nets[0]]
            c.terminal_points = [tuple(np.mean(own, axis=0)) if own else None]  # type: ignore[list-item]
            continue
        assert c.box is not None
        groups, axis = _two_sides(atts, c.box)
        terms: list[str | None] = []
        for gi, g in enumerate(groups):
            gnets = list(dict.fromkeys(n for n, _ in g))
            for n in gnets[1:]:
                join(n, gnets[0])
            if len(gnets) > 1:
                d.issues.append(Issue("joined_at_symbol", f"{c.id}: {len(gnets)} wires on one side; joined",
                                      refs=[c.id], severity="info"))  # fmt: skip
            terms.append(gnets[0] if gnets else None)
            if g:
                term_side_pt[(c.id, gi)] = tuple(np.mean([p for _, p in g], axis=0))  # type: ignore[assignment]
            else:
                b = c.box
                term_side_pt[(c.id, gi)] = (
                    ((b[0] + b[2]) / 2, b[1] if gi == 0 else b[3]) if axis == 1 else (b[0] if gi == 0 else b[2], (b[1] + b[3]) / 2)
                )
        if sym.model == "none":  # CT on the line: both sides one node
            if terms[0] and terms[1]:
                uf.union(terms[0], terms[1])
            c.terminals = []
            through[c.id] = terms
            c.terminal_points = [term_side_pt.get((c.id, 0)), term_side_pt.get((c.id, 1))]
            continue
        if terms[0] and terms[0] == terms[1]:
            d.issues.append(Issue("shorted", f"{c.id} ({c.cls}): both ends on the same wire", refs=[c.id]))
        c.terminals = terms
        c.terminal_points = [term_side_pt.get((c.id, 0)), term_side_pt.get((c.id, 1))]

    # ---------------------------------------------------------------- cross-check with the model's wiring
    by_mark: dict[str, list[Component]] = defaultdict(list)
    for c in comps:
        for m in c.marks:
            by_mark[m].append(c)
    line_nets = {mark.id: line_net(tracing, mark.box) for mark in layers.marks if mark.kind == "line"}

    def nets_of_mark(mid: str) -> set[str]:
        if mid in line_nets:
            n = line_nets[mid]
            return {uf.find(n.id)} if n else set()
        return {uf.find(t) for c in by_mark.get(mid, []) for t in c.terminals if t}

    for pair, share in sorted(reading.connections.items(), key=lambda kv: -kv[1]):
        a, b = sorted(pair)
        if share < 0.5:
            continue
        if nets_of_mark(a) & nets_of_mark(b):
            continue
        if a not in by_mark and a not in line_nets or b not in by_mark and b not in line_nets:
            continue
        # Repair only where tracing left an end open. A terminal on a stub (a wire that reaches no other symbol: a
        # pen lift or a smudge cut it) counts as open. Open end to open end first (the cut wire between them),
        # otherwise the open end takes the other mark's nearest net.
        members: dict[str, int] = defaultdict(int)
        for c in comps:
            for t in {uf.find(t) for t in c.terminals if t}:
                members[t] += 1

        def open_terms(mid: str) -> list[tuple[Component, int]]:
            return [(c, i) for c in by_mark.get(mid, []) for i, t in enumerate(c.terminals)
                    if t is None or members[uf.find(t)] <= 1]  # fmt: skip

        def tpt(ci: tuple[Component, int]) -> Point:
            return term_side_pt.get((ci[0].id, ci[1]), box_center(ci[0].box))

        oa, ob = open_terms(a), open_terms(b)
        linked: tuple[Component, int, str] | None = None
        if oa and ob:
            (ca, ia), (cb, ib) = min(((p, q) for p in oa for q in ob), key=lambda pq: _dist(tpt(pq[0]), tpt(pq[1])))
            ta, tb = ca.terminals[ia], cb.terminals[ib]
            if ta is None and tb is None:
                new = f"P{len(net_pts) + 1}"
                net_pts[new] = [tpt((ca, ia)), tpt((cb, ib))]
                ca.terminals[ia] = cb.terminals[ib] = new
            elif ta is None:
                ca.terminals[ia] = tb
            elif tb is None:
                cb.terminals[ib] = ta
            else:
                join(ta, tb)
            linked = (ca, ia, b)
        else:
            root_pts: dict[str, list[Point]] = defaultdict(list)
            for k, pts in net_pts.items():
                root_pts[uf.find(k)] += pts
            for x, y, ox in ((a, b, oa), (b, a, ob)):
                target_nets = nets_of_mark(y)
                if not ox or not target_nets:
                    continue
                ty = _mark_point(y, by_mark, layers)
                c, i = min(ox, key=lambda ci: _dist(tpt(ci), ty))
                tp = tpt((c, i))
                tnet = min(target_nets, key=lambda n: min((_dist(tp, p) for p in root_pts.get(n) or [ty]), default=1e9))
                if c.terminals[i] is None:
                    c.terminals[i] = tnet
                else:
                    join(c.terminals[i], tnet)
                linked = (c, i, y)
                break
        if linked is not None:
            c, i, y = linked
            c.confidence = round(c.confidence * 0.8, 3)
            d.issues.append(Issue("proposed_connection", f"No wire traced from {c.id} terminal {i} to mark {y}, "
                                  f"but {share:.0%} of model readings say they are wired; connected (check)",
                                  refs=[c.id, y], severity="warning"))  # fmt: skip
        else:
            d.issues.append(Issue("vlm_disagrees", f"Model readings ({share:.0%}) say marks {a} and {b} are wired; "
                                  "the traced wires do not join them", refs=[a, b], severity="warning"))  # fmt: skip
    for m in reading.missed:
        d.issues.append(Issue("missed_symbol", f"Model sees an unmarked {m.get('class')} near mark {m.get('near')}"
                              f"{(': ' + m['where']) if m.get('where') else ''}", refs=[str(m.get('near'))]))  # fmt: skip

    # ---------------------------------------------------------------- final nets
    used: dict[str, list[str]] = defaultdict(list)
    raw: dict[str, list[str | None]] = {}  # component -> the traced net at each terminal, before nets are merged
    for c in comps:
        raw[c.id] = list(c.terminals)
        c.terminals = [uf.find(t) if t else None for t in c.terminals]
        for t in c.terminals:
            if t:
                used[t].append(c.id)
    members: dict[str, list[str]] = defaultdict(list)
    for nid in net_pts:
        members[uf.find(nid)].append(nid)
    order = sorted(used, key=lambda r: _net_point(members.get(r, [r]), net_pts)[::-1])
    for c in comps:  # the sides of a CT, after the nets other symbols use (so their numbering stays as it was)
        if c.id in through:
            raw[c.id] = list(through[c.id])
            c.terminals = [uf.find(t) if t else None for t in through[c.id]]
            order += [t for t in dict.fromkeys(c.terminals) if t and t not in used and t not in order]
    rename: dict[str, str] = {}
    piece_of: dict[str, str] = {}  # piece root (seg) -> piece id
    for root in order:
        nid = f"N{len(rename) + 1}"
        rename[root] = nid
        label, kv = None, None
        is_bus = False
        boxes: list[Box] = []
        for m in members.get(root, [root]):
            if m in bus_info:
                is_bus = True
                label = label or bus_info[m][0]
                kv = kv or bus_info[m][1]
            if m in bus_box:
                boxes.append(bus_box[m])
        extent = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)) if boxes else None
        if extent is None:  # a busbar drawn as a plain long line: its extent still places the SLD busbar
            extent = _bar_extent([q for m in members.get(root, [root]) for q in traced_paths.get(m, [])], w, prep.stroke)
        # pieces: the busbar's first, else the one most terminals are on
        load: dict[str, int] = defaultdict(int)
        for m in members.get(root, [root]):
            load[seg.find(m)] += 0
        for terms in raw.values():
            for t in terms:
                if t and uf.find(t) == root:
                    load[seg.find(t)] += 1
        bar = {seg.find(m) for m in members.get(root, [root]) if m in bus_box}
        ranked = sorted(load, key=lambda p: (p not in bar, -load[p]))
        for k, p in enumerate(ranked):
            piece_of[p] = nid if k == 0 else f"{nid}/{k + 1}"
        pieces = [piece_of[p] for p in ranked] if len(ranked) > 1 else []
        d.nets.append(Net(nid, _net_point(members.get(root, [root]), net_pts), label, is_bus, kv, extent=extent,
                          pieces=pieces))  # fmt: skip
    for c in comps:
        c.pieces = [piece_of.get(seg.find(t)) if t else None for t in raw[c.id]]
        c.terminals = [rename.get(t) if t else None for t in c.terminals]
    d.wires, d.wire_pieces = [], []
    for net in tracing.nets:
        for path in net.paths:
            d.wires.append(path)
            d.wire_pieces.append(piece_of.get(seg.find(net.id)))
    d.components = [c for c in comps if c.cls in catalogue.SYMBOLS and catalogue.SYMBOLS[c.cls].model not in ("none", "bus")]
    d.components += [c for c in comps if c.cls not in catalogue.SYMBOLS]
    d.extras = [c for c in comps if c.cls in catalogue.SYMBOLS and catalogue.SYMBOLS[c.cls].model == "none"]
    return d, tracing


def _dist(p: Point, q: Point) -> float:
    return float(np.hypot(p[0] - q[0], p[1] - q[1]))


def _mark_point(mid: str, by_mark, layers: InkLayers) -> Point:
    for m in layers.marks:
        if m.id == mid:
            return box_center(m.box)
    return (0.0, 0.0)


def _net_point(nids: list[str], net_pts: dict[str, list[Point]]) -> Point:
    pts = [p for n in nids for p in net_pts.get(n, [])]
    if not pts:
        return (0.0, 0.0)
    arr = np.array(pts)
    return (round(float(arr[:, 0].mean()), 1), round(float(arr[:, 1].mean()), 1))


def _bar_extent(paths: list[list[Point]], width: int, stroke: float) -> Box | None:
    """Box of a busbar drawn as a plain line: the net's longest run of collinear straight wire pieces (tracing
    splits a bar at every tee), if one run clearly dominates."""
    tol = max(3.0, stroke * 2)
    runs: dict[tuple[str, int], list[Box]] = {}
    for path in paths:
        if len(path) < 2:
            continue
        xs, ys = [q[0] for q in path], [q[1] for q in path]
        if max(ys) - min(ys) <= tol and max(xs) - min(xs) > tol:
            key = ("h", round(sum(ys) / len(ys) / tol))
        elif max(xs) - min(xs) <= tol and max(ys) - min(ys) > tol:
            key = ("v", round(sum(xs) / len(xs) / tol))
        else:
            continue
        runs.setdefault(key, []).append((int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))))
    if not runs:
        return None
    def coverage(item: tuple[tuple[str, int], list[Box]]) -> float:
        (axis, _), boxes = item
        return sum((b[2] - b[0]) if axis == "h" else (b[3] - b[1]) for b in boxes)
    ranked = sorted(runs.items(), key=coverage, reverse=True)
    best = coverage(ranked[0])
    if best < max(120.0, width * 0.2) or (len(ranked) > 1 and coverage(ranked[1]) * 1.5 > best):
        return None
    boxes = ranked[0][1]
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
