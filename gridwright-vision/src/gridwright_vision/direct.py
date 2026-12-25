"""Vision-only mode: the model returns the whole netlist. Used when ink analysis finds nothing usable (a very
faint photo, a coloured rendering) or on request. Less accurate on connectivity than the hybrid mode, because no
wire is traced; every element is marked ``evidence = vlm``."""

from __future__ import annotations

from gridwright_vision import catalogue
from gridwright_vision.config import Settings
from gridwright_vision.diagram import Component, Diagram, Issue, Net
from gridwright_vision.image import Prepared
from gridwright_vision.ratings import parse
from gridwright_vision.vlm.client import Request, VisionClient
from gridwright_vision.vlm.prompts import DIRECT_SCHEMA, SYSTEM, direct_text


def read_direct(prep: Prepared, client: VisionClient, s: Settings) -> Diagram:
    w, h = prep.size
    r = client.ask(Request(name="direct", system=SYSTEM, text=direct_text(), images=[prep.color],
                           schema=DIRECT_SCHEMA, model=s.models[0], temperature=s.temperature))  # fmt: skip
    d = Diagram(width=w, height=h, title=r.get("title"), mode="direct",
                voltages_kv=[float(v) for v in r.get("voltages_kv") or [] if isinstance(v, int | float)])  # fmt: skip
    comps: dict[str, Component] = {}
    for e in r.get("components") or []:
        cid = f"V{str(e.get('id', len(comps) + 1)).strip()}"
        cls = e.get("class") if e.get("class") in catalogue.SYMBOLS else "unknown"
        box = None
        if isinstance(e.get("box"), list) and len(e["box"]) == 4:
            x0, y0, x1, y1 = (float(v) for v in e["box"])
            box = (int(x0 * w / 1000), int(y0 * h / 1000), int(x1 * w / 1000), int(y1 * h / 1000))
        text = str(e.get("text") or "")
        ratings = parse(" ".join(filter(None, [e.get("name"), text])))
        sym = catalogue.get(cls)
        n_terms = sym.terminals if sym and sym.terminals else 0
        comps[str(e.get("id"))] = Component(
            id=cid, cls=cls, box=box, name=e.get("name"), text=text, ratings=ratings,
            normally_open=bool(e.get("normally_open")) or bool(ratings.get("normally_open")),
            terminals=[None] * n_terms, confidence=0.5, evidence="vlm",
        )  # fmt: skip
    for k, n in enumerate(r.get("nodes") or [], start=1):
        nid = f"N{k}"
        pts = []
        for t in n.get("terminals") or []:
            cid, _, idx = str(t).rpartition(".")
            c = comps.get(cid) or comps.get(str(t))
            if c is None:
                continue
            sym = catalogue.get(c.cls)
            if sym is not None and sym.terminals == 0:
                c.terminals.append(nid)
            else:
                i = int(idx) if idx.isdigit() else 0
                if i < len(c.terminals):
                    if c.terminals[i] is not None:
                        d.issues.append(Issue("direct_conflict", f"{c.id} terminal {i} listed in two nodes", [c.id]))
                    c.terminals[i] = nid
            if c.box:
                pts.append(((c.box[0] + c.box[2]) / 2, (c.box[1] + c.box[3]) / 2))
        point = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)) if pts else None
        kv = n.get("kv") if isinstance(n.get("kv"), int | float) else parse(n.get("label") or "").get("kv")
        d.nets.append(Net(nid, point, n.get("label"), bool(n.get("is_busbar")), kv, confidence=0.5))
    d.components = list(comps.values())
    d.issues.append(Issue("vision_only", "Read by the vision model alone (no wire tracing): check every connection",
                          severity="warning"))  # fmt: skip
    return d
