"""Drawings of the result: the reconstruction the critic compares with the original, and a network preview."""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from gridwright_vision import catalogue
from gridwright_vision.diagram import Diagram, box_center

_TYPE_COLOR = {
    "breaker": (40, 40, 200), "switch": (40, 140, 40), "fuse": (160, 60, 160), "transformer": (200, 100, 20),
    "spot_load": (60, 60, 60), "shunt_capacitor": (0, 140, 200), "cable": (120, 80, 0), "overhead_line": (120, 80, 0),
}  # fmt: skip


def _edge_point(box, toward) -> tuple[int, int]:
    cx, cy = box_center(box)
    dx, dy = toward[0] - cx, toward[1] - cy
    hw, hh = max(1, (box[2] - box[0]) / 2), max(1, (box[3] - box[1]) / 2)
    t = 1.0 / max(abs(dx) / hw, abs(dy) / hh, 1e-6)
    t = min(t, 1.0)
    return int(cx + dx * t), int(cy + dy * t)


def render_diagram(d: Diagram) -> np.ndarray:
    img = np.full((d.height, d.width, 3), 255, np.uint8)
    scale = max(0.45, min(1.1, max(d.width, d.height) / 2600))
    nets = {n.id: n for n in d.nets}
    for n in d.nets:
        if n.point is None:
            continue
        p = (int(n.point[0]), int(n.point[1]))
        for c in d.components:
            if c.box is None:
                continue
            for t in c.terminals:
                if t == n.id:
                    cv2.line(img, p, _edge_point(c.box, p), (150, 150, 150), 2, cv2.LINE_AA)
        cv2.circle(img, p, 6 if n.is_busbar else 3, (90, 90, 90), -1)
        if n.label:
            cv2.putText(img, n.label, (p[0] + 6, p[1] - 6), cv2.FONT_HERSHEY_SIMPLEX, scale * 0.8, (90, 90, 90), 1, cv2.LINE_AA)
    for c in d.components:
        if c.box is None:
            continue
        x0, y0, x1, y1 = c.box
        color = (0, 0, 220) if c.cls not in catalogue.SYMBOLS else (30, 30, 30)
        cv2.rectangle(img, (x0, y0), (x1, y1), color, 2)
        label = f"[{','.join(c.marks)}] {c.cls}{' ' + c.name if c.name else ''}{' (NO)' if c.normally_open else ''}"
        cv2.putText(img, label, (x1 + 4, (y0 + y1) // 2), cv2.FONT_HERSHEY_SIMPLEX, scale * 0.7, color, 1, cv2.LINE_AA)
        for i, t in enumerate(c.terminals):
            if t is None or t not in nets:
                vertical = (y1 - y0) >= (x1 - x0)
                p = ((x0 + x1) // 2, y0 if i == 0 else y1) if vertical else (x0 if i == 0 else x1, (y0 + y1) // 2)
                cv2.circle(img, p, 7, (0, 0, 230), 2)
    return img


def render_network(
    network: dict[str, Any], sld: dict[str, Any] | None = None, width: int = 1600, height: int = 1200
) -> np.ndarray:
    """A plain preview of a network.schema JSON at the node positions of its SLD document."""
    from gridwright_vision.sld import node_positions

    where = node_positions(sld, network) if sld else {}
    nodes = {n["id"]: where.get(n["id"]) for n in network.get("nodes", [])}
    pts = np.array([p for p in nodes.values() if p], float) if any(nodes.values()) else np.zeros((1, 2))
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    span = np.maximum(hi - lo, 1)
    f = min((width - 160) / span[0], (height - 160) / span[1])

    def xy(node_id: str) -> tuple[int, int] | None:
        p = nodes.get(node_id)
        return None if p is None else (int(80 + (p[0] - lo[0]) * f), int(80 + (p[1] - lo[1]) * f))

    img = np.full((height, width, 3), 255, np.uint8)
    devs: dict[str, list[dict[str, Any]]] = {}
    for dv in network.get("devices", []):
        devs.setdefault(dv["section_id"], []).append(dv)
    for s in network.get("sections", []):
        a, b = xy(s["from_node"]), xy(s["to_node"])
        if a is None or b is None:
            continue
        ds = devs.get(s["id"], [])
        color = _TYPE_COLOR.get(ds[0]["type"], (0, 0, 0)) if ds else (0, 0, 0)
        cv2.line(img, a, b, color, 2, cv2.LINE_AA)
        if ds:
            m = ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2)
            dv = ds[0]
            tag = f"{dv['type']}{' ' + dv['label'] if dv.get('label') else ''}{' OPEN' if dv.get('state') == 'open' else ''}"
            cv2.rectangle(img, (m[0] - 5, m[1] - 5), (m[0] + 5, m[1] + 5), color, -1)
            cv2.putText(img, tag, (m[0] + 8, m[1] + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1, cv2.LINE_AA)
    for nid, p in nodes.items():
        q = xy(nid)
        if q is not None:
            head = nid == network.get("head_node_id")
            cv2.circle(img, q, 7 if head else 3, (0, 0, 200) if head else (80, 80, 80), -1)
    return img
