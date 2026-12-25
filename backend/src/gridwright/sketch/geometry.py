"""Wire geometry of a hand-drawn SLD (docs/sld-sketch-import.md, step 3).

Deterministic and training-free. With the symbols (and text) masked out, the remaining ink is thinned to a
one-pixel skeleton and turned into a graph:

* **segments** are traced strokes between end points and junction points;
* a point where three strokes meet is a drawn **T junction** (connected);
* where four strokes meet as two straight lines, the lines **cross** and are *not* connected unless a
  junction **dot** is drawn there (IEC 60617 convention);
* a **knot** of four or more strokes through which exactly one straight line runs (an unrecognised CT coil, an
  arrester branch, a label touching the wire) is joined: the line is continuous and the side strokes hang off it;
* anything else (no straight line through, or two straight lines crossing amid other strokes) is **ambiguous**
  and left to the planner.

Segments joined through junctions form **nets** (one net = one electrical node). The free ends of the nets are
where wires reach symbols. Near misses (a stroke ending just short of another) are reported as candidates,
never joined silently.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from gridwright.sketch.ir import BBox, Point

Array = np.ndarray[Any, Any]
_NEIGHBOURS = ((-1, 0), (0, 1), (1, 0), (0, -1), (-1, 1), (1, 1), (1, -1), (-1, -1))  # 4-neighbours first


@dataclass
class Segment:
    id: int
    a: int  # node ids at both ends
    b: int
    pixels: list[tuple[int, int]]  # (y, x) along the stroke

    @property
    def length(self) -> float:
        return float(len(self.pixels))

    def polyline(self, epsilon: float) -> list[Point]:
        pts = np.array([[x, y] for y, x in self.pixels], np.int32).reshape(-1, 1, 2)
        simplified = cv2.approxPolyDP(pts, epsilon, False) if len(pts) > 2 else pts
        return [(float(p[0][0]), float(p[0][1])) for p in simplified]


@dataclass
class GNode:
    id: int
    point: Point
    kind: str = "end"  # end | junction | crossing | ambiguous | bend
    dot: bool = False
    segments: list[int] = field(default_factory=list)


@dataclass
class Net:
    """Strokes that are electrically one node."""

    id: int
    segments: list[int]
    ends: list[Point]  # free stroke ends (where symbols are reached, or dangling)


@dataclass
class Crossing:
    point: Point
    nets: list[int]
    kind: str  # crossing (two lines, no dot: not connected) | ambiguous
    confidence: float


@dataclass
class WireGraph:
    nodes: dict[int, GNode]
    segments: dict[int, Segment]
    nets: list[Net]
    crossings: list[Crossing]
    stroke_px: float
    net_of_segment: dict[int, int]
    label: Array  # net index + 1 per skeleton pixel (0 = none), for near-miss searches
    junction_points: list[Point] = field(default_factory=list)
    knot_points: list[Point] = field(
        default_factory=list
    )  # knots joined because a straight line runs through

    def nearest_net(
        self, point: Point, radius: float, exclude: int | None = None
    ) -> tuple[int, float] | None:
        """The closest net within ``radius`` pixels of ``point`` (other than ``exclude``)."""
        h, w = self.label.shape
        r = math.ceil(radius)
        x, y = round(point[0]), round(point[1])
        y0, y1, x0, x1 = max(0, y - r), min(h, y + r + 1), max(0, x - r), min(w, x + r + 1)
        window = self.label[y0:y1, x0:x1]
        ys, xs = np.nonzero(window)
        best: tuple[int, float] | None = None
        for yy, xx in zip(ys, xs, strict=True):
            net = int(window[yy, xx]) - 1
            if net == exclude:
                continue
            d = math.hypot(xx + x0 - point[0], yy + y0 - point[1])
            if d <= radius and (best is None or d < best[1]):
                best = (net, d)
        return best


# ------------------------------------------------------------------------------------------ thinning
def thin(mask: Array) -> Array:
    """Zhang-Suen thinning (vectorised). ``mask`` is boolean; returns a boolean one-pixel skeleton."""
    img = np.pad(mask.astype(np.uint8), 1)
    while True:
        changed = False
        for step in (0, 1):
            p2, p3, p4 = img[:-2, 1:-1], img[:-2, 2:], img[1:-1, 2:]
            p5, p6, p7 = img[2:, 2:], img[2:, 1:-1], img[2:, :-2]
            p8, p9 = img[1:-1, :-2], img[:-2, :-2]
            centre = img[1:-1, 1:-1]
            neighbours = p2 + p3 + p4 + p5 + p6 + p7 + p8 + p9
            ring = (p2, p3, p4, p5, p6, p7, p8, p9, p2)
            transitions = sum(((ring[i] == 0) & (ring[i + 1] == 1)).astype(np.uint8) for i in range(8))
            if step == 0:
                c1, c2 = p2 * p4 * p6, p4 * p6 * p8
            else:
                c1, c2 = p2 * p4 * p8, p2 * p6 * p8
            remove = (
                (centre == 1)
                & (neighbours >= 2)
                & (neighbours <= 6)
                & (transitions == 1)
                & (c1 == 0)
                & (c2 == 0)
            )
            if remove.any():
                centre[remove] = 0
                changed = True
        if not changed:
            break
    return img[1:-1, 1:-1].astype(bool)


def _degree(skel: Array) -> Array:
    s = skel.astype(np.uint8)
    kernel = np.ones((3, 3), np.float32)
    kernel[1, 1] = 0
    return cv2.filter2D(s, cv2.CV_16S, kernel, borderType=cv2.BORDER_CONSTANT) * s


# ------------------------------------------------------------------------------------------ graph
def _trace(skel: Array) -> tuple[dict[int, GNode], dict[int, Segment]]:
    h, w = skel.shape
    deg = _degree(skel)
    junction = (deg >= 3) & skel
    # Junction pixels within a pixel of each other form one junction (thinning leaves small clusters).
    grown = cv2.dilate(junction.astype(np.uint8), np.ones((3, 3), np.uint8))
    count, clusters = cv2.connectedComponents(grown, connectivity=8)
    node_label = np.zeros((h, w), np.int32)
    node_label[junction] = clusters[junction]
    nodes: dict[int, GNode] = {}
    jy, jx = np.nonzero(node_label)
    labels_at = node_label[jy, jx]
    sums_x = np.bincount(labels_at, weights=jx, minlength=count)
    sums_y = np.bincount(labels_at, weights=jy, minlength=count)
    sizes = np.bincount(labels_at, minlength=count)
    for found in np.nonzero(sizes)[0]:
        lid = int(found)
        nodes[lid] = GNode(
            lid, (float(sums_x[lid] / sizes[lid]), float(sums_y[lid] / sizes[lid])), kind="junction"
        )
    next_id = count
    for y, x in zip(*np.nonzero((deg == 1) & skel), strict=True):
        node_label[y, x] = next_id
        nodes[next_id] = GNode(next_id, (float(x), float(y)), kind="end")
        next_id += 1

    visited = np.zeros((h, w), bool)
    segments: dict[int, Segment] = {}
    pairs: set[tuple[int, int]] = set()

    def inside(y: int, x: int) -> bool:
        return 0 <= y < h and 0 <= x < w

    def walk(start_node: int, py: int, px: int, qy: int, qx: int) -> None:
        path = [(py, px), (qy, qx)]
        visited[qy, qx] = True
        prev, cur = (py, px), (qy, qx)
        while True:
            end_node = None
            nxt = None
            for dy, dx in _NEIGHBOURS:
                ny, nx = cur[0] + dy, cur[1] + dx
                if not inside(ny, nx) or not skel[ny, nx] or (ny, nx) == prev:
                    continue
                label = node_label[ny, nx]
                if label and (label != start_node or len(path) > 3):
                    end_node = int(label)
                    path.append((ny, nx))
                    break
                if not label and not visited[ny, nx] and nxt is None:
                    nxt = (ny, nx)
            if end_node is not None:
                break
            if nxt is None:  # stroke ends without an end-point pixel (rare): make one
                nonlocal_id = max(nodes) + 1 if nodes else 1
                nodes[nonlocal_id] = GNode(nonlocal_id, (float(cur[1]), float(cur[0])), kind="end")
                node_label[cur] = nonlocal_id
                node_pixels[nonlocal_id] = [cur]
                end_node = nonlocal_id
                break
            visited[nxt] = True
            path.append(nxt)
            prev, cur = cur, nxt
        sid = len(segments) + 1
        segments[sid] = Segment(sid, start_node, end_node, path)
        nodes[start_node].segments.append(sid)
        nodes[end_node].segments.append(sid)

    # Pixels of every node, collected once (a scan of the whole image per node is quadratic on busy sheets).
    node_pixels: dict[int, list[tuple[int, int]]] = {}
    for y, x in zip(*np.nonzero(node_label), strict=True):
        node_pixels.setdefault(int(node_label[y, x]), []).append((int(y), int(x)))

    def trace_from(node_id: int) -> None:
        for y, x in node_pixels.get(node_id, ()):
            for dy, dx in _NEIGHBOURS:
                ny, nx = y + dy, x + dx
                if not inside(ny, nx) or not skel[ny, nx]:
                    continue
                label = int(node_label[ny, nx])
                if label == 0 and not visited[ny, nx]:
                    walk(node_id, int(y), int(x), int(ny), int(nx))
                elif label and label != node_id:
                    key = (min(label, node_id), max(label, node_id))
                    if key not in pairs:  # two nodes touching directly: a one-pixel segment
                        pairs.add(key)
                        sid = len(segments) + 1
                        segments[sid] = Segment(sid, node_id, label, [(int(y), int(x)), (ny, nx)])
                        nodes[node_id].segments.append(sid)
                        nodes[label].segments.append(sid)

    for node_id in list(nodes):
        trace_from(node_id)
    # Closed loops without any end or junction: start one at an arbitrary pixel of each.
    for y, x in np.argwhere(skel & ~visited & (node_label == 0)):
        y, x = int(y), int(x)
        if visited[y, x]:
            continue  # traced as part of an earlier loop
        nid = max(nodes) + 1 if nodes else 1
        nodes[nid] = GNode(nid, (float(x), float(y)), kind="bend")
        node_label[y, x] = nid
        node_pixels[nid] = [(y, x)]
        visited[y, x] = True
        trace_from(nid)
    return nodes, segments


def _remove_segment(nodes: dict[int, GNode], segments: dict[int, Segment], sid: int) -> None:
    s = segments.pop(sid)
    for n in (s.a, s.b):
        if n in nodes and sid in nodes[n].segments:
            nodes[n].segments.remove(sid)


def _prune(nodes: dict[int, GNode], segments: dict[int, Segment], spur: float) -> None:
    """Remove short spurs (thinning artefacts, pen flicks) and tiny isolated strokes (text residue)."""
    for _ in range(3):
        removed = False
        for sid, s in list(segments.items()):
            ends = [len(nodes[s.a].segments), len(nodes[s.b].segments)]
            spur_on_junction = s.length < spur and ends.count(1) == 1 and max(ends) >= 3
            speck = s.length < spur * 1.5 and ends == [1, 1]
            if spur_on_junction or speck:
                _remove_segment(nodes, segments, sid)
                removed = True
        if not removed:
            break
    for nid in [n for n, node in nodes.items() if not node.segments]:
        del nodes[nid]


def _direction(segment: Segment, node: GNode, reach: int) -> float:
    """Angle (radians) of the stroke leaving ``node``, measured ``reach`` pixels along it."""
    pixels = segment.pixels if _closer_to_start(segment, node) else segment.pixels[::-1]
    far = pixels[min(len(pixels) - 1, reach)]
    return math.atan2(far[0] - node.point[1], far[1] - node.point[0])


def _closer_to_start(segment: Segment, node: GNode) -> bool:
    sy, sx = segment.pixels[0]
    ey, ex = segment.pixels[-1]
    px, py = node.point
    return math.hypot(sx - px, sy - py) <= math.hypot(ex - px, ey - py)


def _angle_diff(a: float, b: float) -> float:
    d = abs(a - b) % (2 * math.pi)
    return min(d, 2 * math.pi - d)


def _has_dot(ink: Array, point: Point, stroke: float) -> bool:
    """A filled blob noticeably wider than the pen stroke sits on the junction."""
    x, y = round(point[0]), round(point[1])
    r = int(max(3, stroke * 2))
    window = ink[max(0, y - r) : y + r + 1, max(0, x - r) : x + r + 1]
    if not window.any():
        return False
    dist = cv2.distanceTransform((window > 0).astype(np.uint8), cv2.DIST_L2, 5)
    # Two crossing strokes of width w are already ~0.95 w deep at their centre; a drawn dot is much wider.
    return float(dist.max()) >= max(3.5, stroke * 1.25)


def stroke_width(ink: Array) -> float:
    """Typical pen stroke width in pixels (twice the median distance to the background on the ink ridge)."""
    if not ink.any():
        return 3.0
    dist = cv2.distanceTransform((ink > 0).astype(np.uint8), cv2.DIST_L2, 5)
    ridge = dist[(dist >= cv2.dilate(dist, np.ones((3, 3), np.uint8))) & (ink > 0)]
    return float(max(1.0, 2 * np.median(ridge) - 1)) if ridge.size else 3.0


def build_wire_graph(
    ink: Array, masks: list[BBox], stroke_px: float | None = None, *, mask_margin: float | None = None
) -> WireGraph:
    """Trace the wires of ``ink`` (ink = 255) outside the ``masks`` (symbol and text boxes)."""
    stroke = max(1.0, stroke_px if stroke_px is not None else stroke_width(ink))
    work = ink.copy()
    margin = stroke if mask_margin is None else mask_margin
    h, w = work.shape
    for box in masks:
        b = box.expand(margin)
        x0, y0 = max(0, int(b.x0)), max(0, int(b.y0))
        x1, y1 = min(w, math.ceil(b.x1) + 1), min(h, math.ceil(b.y1) + 1)
        work[y0:y1, x0:x1] = 0
    skel = thin(work > 0)
    nodes, segments = _trace(skel)
    _prune(nodes, segments, spur=2.5 * stroke + 4)

    # Junction classification
    reach = int(max(4, 3 * stroke))
    parent: dict[int, int] = {sid: sid for sid in segments}

    def find(s: int) -> int:
        while parent[s] != s:
            parent[s] = parent[parent[s]]
            s = parent[s]
        return s

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    ambiguous_points: list[tuple[Point, list[int], str, float]] = []
    junction_points: list[Point] = []
    knot_points: list[Point] = []
    for node in nodes.values():
        sids = node.segments
        degree = len(sids)
        if degree <= 1:
            node.kind = "end"
            continue
        if degree == 2:
            node.kind = "bend"
            union(sids[0], sids[1])
            continue
        node.dot = _has_dot(work, node.point, stroke)
        if degree == 3 or node.dot:
            node.kind = "junction"
            junction_points.append(node.point)
            for s in sids[1:]:
                union(sids[0], s)
            continue
        if degree == 4:
            angles = [_direction(segments[s], node, reach) for s in sids]
            best = None
            for i, j, k, m in ((0, 1, 2, 3), (0, 2, 1, 3), (0, 3, 1, 2)):
                err = abs(math.pi - _angle_diff(angles[i], angles[j])) + abs(
                    math.pi - _angle_diff(angles[k], angles[m])
                )
                if best is None or err < best[0]:
                    best = (err, (i, j), (k, m))
            assert best is not None
            err, first, second = best
            if err < math.radians(50):
                node.kind = "crossing"
                union(sids[first[0]], sids[first[1]])
                union(sids[second[0]], sids[second[1]])
                confidence = max(0.5, 1 - err / math.radians(50) * 0.5)
                ambiguous_points.append(
                    (node.point, [sids[first[0]], sids[second[0]]], "crossing", confidence)
                )
                continue
        angles = [_direction(segments[s], node, reach) for s in sids]
        straight = [
            (i, j)
            for i in range(degree)
            for j in range(i + 1, degree)
            if abs(math.pi - _angle_diff(angles[i], angles[j])) < math.radians(30)
        ]
        two_lines = any(set(a).isdisjoint(b) for k, a in enumerate(straight) for b in straight[k + 1 :])
        if straight and not two_lines:
            # A straight line runs through a knot of short strokes (an unrecognised CT coil, an arrester or
            # earth-switch branch, a label touching the wire): the line is continuous, its side strokes hang
            # off it. Joined, and reported so the planner can still separate them.
            node.kind = "knot"
            knot_points.append(node.point)
            for s in sids[1:]:
                union(sids[0], s)
            continue
        node.kind = "ambiguous"
        ambiguous_points.append((node.point, list(sids), "ambiguous", 0.3))

    groups: dict[int, list[int]] = {}
    for sid in segments:
        groups.setdefault(find(sid), []).append(sid)
    nets: list[Net] = []
    net_of_segment: dict[int, int] = {}
    for index, sids in enumerate(groups.values()):
        ends: list[Point] = []
        for sid in sids:
            net_of_segment[sid] = index
            for n in (segments[sid].a, segments[sid].b):
                node = nodes[n]
                if node.kind == "end" or node.kind == "ambiguous":
                    ends.append(node.point)
        nets.append(Net(index, sids, _dedupe(ends)))

    crossings = []
    for point, sids, kind, confidence in ambiguous_points:
        nets_here = sorted({net_of_segment[s] for s in sids if s in net_of_segment})
        if len(nets_here) > 1:
            crossings.append(Crossing(point, nets_here, kind, confidence))

    label = np.zeros((h, w), np.int32)
    for sid, seg in segments.items():
        for y, x in seg.pixels:
            label[y, x] = net_of_segment[sid] + 1
    return WireGraph(
        nodes, segments, nets, crossings, stroke, net_of_segment, label, junction_points, knot_points
    )


def _dedupe(points: list[Point], tolerance: float = 1.5) -> list[Point]:
    out: list[Point] = []
    for p in points:
        if all(math.hypot(p[0] - q[0], p[1] - q[1]) > tolerance for q in out):
            out.append(p)
    return out
