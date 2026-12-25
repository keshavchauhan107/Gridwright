"""Deterministic wire tracing: which symbols does each drawn wire join?

Symbols and writing are erased from the ink, the rest is thinned to a one-pixel skeleton and turned into a graph
of endpoints and junctions. Rules:

* a T (three branches) or a junction dot joins its wires;
* four branches without a dot are a crossing: the two straight-through pairs stay separate wires;
* a wire end inside the padding of a symbol box attaches to that symbol (the attachment point is kept, so the
  side of the symbol it reaches is known);
* a small gap between two wire ends facing each other, or between a wire end and a symbol, is bridged and
  reported (pen lift, erased label);
* anything not resolvable becomes an issue, never a guessed connection.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

import cv2
import numpy as np
from skimage.morphology import skeletonize

from gridwright_vision.diagram import Box, Issue, Point

_OFFSETS = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]


@dataclass
class Attachment:
    comp: str
    point: Point
    bridged: bool = False


@dataclass
class TracedNet:
    id: str
    attachments: list[Attachment] = field(default_factory=list)
    points: list[Point] = field(default_factory=list)  # node positions along it
    paths: list[list[Point]] = field(default_factory=list)  # traced wire pieces (skeleton, x/y), for drawing
    length: float = 0.0
    bbox: Box = (0, 0, 0, 0)


@dataclass
class Tracing:
    nets: list[TracedNet]
    issues: list[Issue]


class _UF:
    def __init__(self) -> None:
        self.p: dict[int, int] = {}

    def find(self, a: int) -> int:
        self.p.setdefault(a, a)
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a: int, b: int) -> None:
        self.p[self.find(a)] = self.find(b)


def _pad(b: Box, p: float, w: int, h: int) -> Box:
    return (max(0, int(b[0] - p)), max(0, int(b[1] - p)), min(w, int(b[2] + p)), min(h, int(b[3] + p)))


def _box_dist(pt: Point, b: Box) -> float:
    dx = max(b[0] - pt[0], 0, pt[0] - b[2])
    dy = max(b[1] - pt[1], 0, pt[1] - b[3])
    return float(np.hypot(dx, dy))


def trace(
    ink: np.ndarray,
    stroke: float,
    components: dict[str, Box],
    erase: list[Box],
) -> Tracing:
    h, w = ink.shape
    pad = max(2.0, stroke * 1.0)
    wire = ink.copy()
    for b in erase:
        x0, y0, x1, y1 = _pad(b, 1, w, h)
        wire[y0:y1, x0:x1] = False
    for b in components.values():
        x0, y0, x1, y1 = _pad(b, pad, w, h)
        wire[y0:y1, x0:x1] = False
    dist = cv2.distanceTransform(ink.astype(np.uint8), cv2.DIST_L2, 3)
    skel = skeletonize(wire)
    # neighbour counts
    s8 = skel.astype(np.uint8)
    nb = cv2.filter2D(s8, -1, np.ones((3, 3), np.float32), borderType=cv2.BORDER_CONSTANT) - s8
    nb = np.where(skel, nb, 0)
    is_node = skel & (nb != 2)

    # junction pixels next to each other are one node
    n_lab, node_lab = cv2.connectedComponents(is_node.astype(np.uint8), connectivity=8)
    node_pts: dict[int, list[tuple[int, int]]] = defaultdict(list)
    ys, xs = np.nonzero(is_node)
    for y, x in zip(ys.tolist(), xs.tolist(), strict=True):
        node_pts[int(node_lab[y, x])].append((y, x))

    # walk edges between nodes
    visited = np.zeros_like(skel)
    edges: list[tuple[int, int, list[tuple[int, int]]]] = []
    for nid, pix in node_pts.items():
        for y, x in pix:
            for dy, dx in _OFFSETS:
                yy, xx = y + dy, x + dx
                if not (0 <= yy < h and 0 <= xx < w) or not skel[yy, xx]:
                    continue
                other = int(node_lab[yy, xx])
                if other:
                    if other != nid and other > nid:
                        edges.append((nid, other, [(y, x), (yy, xx)]))
                    continue
                if visited[yy, xx]:
                    continue
                path = [(y, x), (yy, xx)]
                visited[yy, xx] = True
                py, px = y, x
                cy, cx = yy, xx
                end = 0
                while True:
                    nxt = None
                    for ddy, ddx in _OFFSETS:
                        ny, nx_ = cy + ddy, cx + ddx
                        if (ny, nx_) == (py, px) or not (0 <= ny < h and 0 <= nx_ < w) or not skel[ny, nx_]:
                            continue
                        lab = int(node_lab[ny, nx_])
                        if lab and lab != nid or (lab == nid and len(path) > 2):
                            end = lab
                            path.append((ny, nx_))
                            break
                        if lab == 0 and not visited[ny, nx_]:
                            nxt = (ny, nx_)
                    if end:
                        break
                    if nxt is None:
                        break
                    visited[nxt] = True
                    path.append(nxt)
                    py, px, cy, cx = cy, cx, nxt[0], nxt[1]
                if end:
                    edges.append((nid, end, path))
    # tiny loops back into the same junction are thinning artefacts, not wires
    edges = [e for e in edges if e[0] != e[1] or len(e[2]) > stroke * 4 + 4]

    centre: dict[int, Point] = {}
    for nid, pix in node_pts.items():
        arr = np.array(pix, float)
        centre[nid] = (float(arr[:, 1].mean()), float(arr[:, 0].mean()))
    degree: dict[int, int] = defaultdict(int)
    for a, b, _ in edges:
        degree[a] += 1
        degree[b] += 1

    # short edges between junctions are one junction smeared by thinning (an X becomes two Ys)
    merge = _UF()
    short = stroke * 1.6 + 2
    for a, b, path in edges:
        if a != b and len(path) <= short and degree[a] >= 3 and degree[b] >= 3:
            merge.union(a, b)
    groups: dict[int, list[int]] = defaultdict(list)
    for nid in node_pts:
        groups[merge.find(nid)].append(nid)

    def direction(path: list[tuple[int, int]], at_start: bool) -> np.ndarray:
        k = min(len(path) - 1, max(3, int(stroke * 4)))
        p0, p1 = (path[0], path[k]) if at_start else (path[-1], path[-1 - k])
        v = np.array([p1[1] - p0[1], p1[0] - p0[0]], float)
        n = np.linalg.norm(v)
        return v / n if n else v

    # resolve each junction group: joined, or split into straight-through pairs (crossing)
    uf = _UF()
    issues: list[Issue] = []
    # (group, edge index, end) -> virtual node id used for union-find
    port: dict[tuple[int, int], int] = {}
    next_virtual = n_lab + 1
    ext_edges = [(i, e) for i, e in enumerate(edges) if not (merge.find(e[0]) == merge.find(e[1]) and len(e[2]) <= short)]
    ends_by_group: dict[int, list[tuple[int, bool]]] = defaultdict(list)
    for i, (a, b, _p) in ext_edges:
        ends_by_group[merge.find(a)].append((i, True))
        ends_by_group[merge.find(b)].append((i, False))
    for g, ends in ends_by_group.items():
        members = groups[g]
        pts = np.array([centre[m] for m in members])
        cx, cy = pts.mean(axis=0)
        if len(ends) == 4:
            r = int(max(3, stroke * 2))
            y0, y1, x0, x1 = max(0, int(cy) - r), int(cy) + r + 1, max(0, int(cx) - r), int(cx) + r + 1
            dot = float(dist[y0:y1, x0:x1].max()) >= max(1.6, stroke * 0.95)
            if not dot:
                dirs = [direction(edges[i][2], start) for i, start in ends]
                best, best_score = None, 9.0
                for pairing in (((0, 1), (2, 3)), ((0, 2), (1, 3)), ((0, 3), (1, 2))):
                    score = sum(float(dirs[a] @ dirs[b]) for a, b in pairing)  # -2 when both pairs are straight
                    if score < best_score:
                        best, best_score = pairing, score
                if best is not None and best_score < -1.2:
                    for pair in best:
                        vid = next_virtual
                        next_virtual += 1
                        for k in pair:
                            port[(ends[k][0], int(ends[k][1]))] = vid
                    continue
                issues.append(Issue("ambiguous_crossing", f"Four wires meet near ({cx:.0f}, {cy:.0f}) without a "
                                    "dot and do not pass straight through; treated as joined", severity="warning"))  # fmt: skip
        elif len(ends) > 4:
            issues.append(Issue("ambiguous_crossing", f"{len(ends)} wires meet near ({cx:.0f}, {cy:.0f}); "
                                "treated as one junction", severity="warning"))  # fmt: skip
        vid = next_virtual
        next_virtual += 1
        for i, start in ends:
            port[(i, int(start))] = vid
    for i, (a, b, path) in ext_edges:
        uf.union(port[(i, 1)], port[(i, 0)])

    # endpoints (degree 1 groups) and where they attach
    endpoint_info: list[tuple[int, Point, np.ndarray]] = []  # (virtual id, point, outward direction)
    for g, ends in ends_by_group.items():
        if len(ends) == 1:
            i, start = ends[0]
            path = edges[i][2]
            pt_yx = path[0] if start else path[-1]
            d = -direction(path, start)  # pointing out of the wire
            endpoint_info.append((port[(i, int(start))], (float(pt_yx[1]), float(pt_yx[0])), d))

    comp_items = list(components.items())
    attach: dict[int, list[Attachment]] = defaultdict(list)
    dangling: list[tuple[int, Point, np.ndarray]] = []
    reach = pad + stroke * 1.5 + 2
    for vid, pt, d in endpoint_info:
        cands = [(cid, _box_dist(pt, b)) for cid, b in comp_items if _box_dist(pt, b) <= reach]
        if cands:
            cid = min(cands, key=lambda c: c[1])[0]
            attach[vid].append(Attachment(cid, pt))
        else:
            dangling.append((vid, pt, d))

    # bridging small gaps: end to end (facing each other), then end to symbol along its direction
    gap = max(6.0, stroke * 4)
    used: set[int] = set()
    for i, (va, pa, da) in enumerate(dangling):
        for vb, pb, db in dangling[i + 1 :]:
            if va in used or vb in used or uf.find(va) == uf.find(vb):
                continue
            v = np.array([pb[0] - pa[0], pb[1] - pa[1]])
            dn = float(np.linalg.norm(v))
            if dn <= gap and dn > 0 and float(da @ (v / dn)) > 0.7 and float(db @ (-v / dn)) > 0.7:
                uf.union(va, vb)
                used.update((va, vb))
                issues.append(Issue("bridged_gap", f"Joined a {dn:.0f}px gap between wire ends near "
                                    f"({pa[0]:.0f}, {pa[1]:.0f})", severity="info"))  # fmt: skip
    far = gap * 2.5
    for vid, pt, d in dangling:
        if vid in used:
            continue
        best = None
        for cid, b in comp_items:
            dd = _box_dist(pt, b)
            if dd > far:
                continue
            c = np.array([(b[0] + b[2]) / 2 - pt[0], (b[1] + b[3]) / 2 - pt[1]])
            cn = float(np.linalg.norm(c))
            if cn and float(d @ (c / cn)) > 0.8 and (best is None or dd < best[1]):
                best = (cid, dd)
        if best is not None:
            attach[vid].append(Attachment(best[0], pt, bridged=True))
            issues.append(Issue("bridged_gap", f"Wire end near ({pt[0]:.0f}, {pt[1]:.0f}) stops {best[1]:.0f}px "
                                f"short of {best[0]}; attached", refs=[best[0]], severity="info"))  # fmt: skip

    # nets
    members_by_root: dict[int, TracedNet] = {}
    lengths: dict[int, float] = defaultdict(float)
    pts_by_root: dict[int, list[Point]] = defaultdict(list)
    paths_by_root: dict[int, list[list[Point]]] = defaultdict(list)
    step = max(2, int(stroke * 2))
    for i, (a, b, path) in ext_edges:
        r = uf.find(port[(i, 1)])
        lengths[r] += len(path)
        pts_by_root[r] += [(float(path[0][1]), float(path[0][0])), (float(path[-1][1]), float(path[-1][0]))]
        sampled = path[::step] + ([path[-1]] if (len(path) - 1) % step else [])
        paths_by_root[r].append([(float(x), float(y)) for y, x in sampled])
    for vid, atts in attach.items():
        r = uf.find(vid)
        members_by_root.setdefault(r, TracedNet(id=""))
        members_by_root[r].attachments += atts
    nets: list[TracedNet] = []
    for r, net in members_by_root.items():
        pts = pts_by_root.get(r, []) + [a.point for a in net.attachments]
        arr = np.array(pts)
        net.points = pts
        net.paths = paths_by_root.get(r, [])
        net.length = lengths.get(r, 0.0)
        net.bbox = (int(arr[:, 0].min()), int(arr[:, 1].min()), int(arr[:, 0].max()), int(arr[:, 1].max()))
        nets.append(net)
    nets.sort(key=lambda n: (n.bbox[1], n.bbox[0]))
    for k, net in enumerate(nets, start=1):
        net.id = f"W{k}"
    n_dangling = sum(1 for vid, _, _ in dangling if vid not in used and uf.find(vid) not in members_by_root)
    if n_dangling:
        issues.append(Issue("unattached_wire", f"{n_dangling} wire end(s) reach no symbol (ignored: frame, "
                            "annotation or unrecognised symbol)", severity="info"))  # fmt: skip
    return Tracing(nets=nets, issues=issues)


def line_net(tracing: Tracing, box: Box) -> TracedNet | None:
    """The traced net running along a long-line mark (to label busbars)."""
    best, best_n = None, 0
    for net in tracing.nets:
        n = sum(1 for p in net.points if box[0] - 3 <= p[0] <= box[2] + 3 and box[1] - 3 <= p[1] <= box[3] + 3)
        if n > best_n:
            best, best_n = net, n
    return best
