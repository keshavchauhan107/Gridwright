"""``gridwright-vision view``: one self-contained HTML page showing each converted drawing with its SLD laid over it.

Reads ``<name>.sld.json`` (+ ``.underlay.jpg``, ``.report.json``) from an output folder and embeds them, so the
page opens anywhere without a server. The SLD document (SLD document 2.0, the editor's ``DiagramFile``) is drawn
with the platform's own symbols: the ``svg`` of the vendored symbol catalogue, placed by each element's
``layout`` (hotspot, turn, mirror, scale) exactly as the SLD editor places it. A slider fades the drawing in and
out, so wrong readings stand out where the digital SLD and the ink disagree.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from gridwright_vision import sld as sld_doc


def _load(folder: Path, stem: str, suffix: str) -> Any:
    p = folder / f"{stem}{suffix}"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def scene(doc: dict[str, Any]) -> dict[str, Any]:
    """A document resolved for drawing: symbols with their transform, busbar lines, junction dots, wire polylines.
    Items without a placement (the editor lays those out itself) are listed in ``unplaced``."""
    symbols = sld_doc.symbols()
    degree: dict[str, int] = {}
    for w in doc.get("wires", []):
        for end in w.get("ends", []):
            degree[end] = degree.get(end, 0) + 1
    out: dict[str, Any] = {"symbols": [], "buses": [], "dots": [], "wires": [], "unplaced": []}
    for e in doc.get("elements", []):
        p = sld_doc.placement(doc, e["id"])
        sym = symbols.get(e["kind"])
        if p is None or sym is None:
            out["unplaced"].append(e.get("name") or e["id"])
            continue
        vx, vy, vw, vh = (float(v) for v in sym["viewBox"].split())
        corners = [sld_doc.transform(c, p) for c in ((vx, vy), (vx + vw, vy), (vx, vy + vh), (vx + vw, vy + vh))]
        state = e.get("state") or {}
        out["symbols"].append({
            "id": e["id"], "kind": e["kind"], "name": e.get("name") or "", "ref": e.get("ref"),
            "at": p["at"], "rot": p.get("rot", 0), "mirror": bool(p.get("mirror")), "scale": p.get("scale", 1.0),
            "open": bool(state.get("open") or state.get("blown")),
            "label": [round(max(c[0] for c in corners) + 3, 1), round(sum(c[1] for c in corners) / 4 + 3, 1)],
            "note": e.get("note"), "params": e.get("params"),
        })  # fmt: skip
    for b in doc.get("buses", []):
        lay = b.get("layout")
        if not lay:
            out["unplaced"].append(b.get("name") or b["id"])
            continue
        h = lay["span"] / 2
        (x, y), upright = lay["at"], lay.get("rot", 0) in (90, 270)
        out["buses"].append({"id": b["id"], "name": b.get("name") or "",
                             "line": [x, y - h, x, y + h] if upright else [x - h, y, x + h, y]})  # fmt: skip
    for j in doc.get("junctions", []):
        if j.get("layout") and degree.get(j["id"], 0) >= 3:
            out["dots"].append(j["layout"]["at"])
    for w in doc.get("wires", []):
        pts = sld_doc.wire_points(doc, w)
        if pts:
            out["wires"].append({"id": w["id"], "ref": w.get("ref"), "points": [[round(x, 2), round(y, 2)] for x, y in pts]})
    return out


def build_view(folder: str | Path, out: str | Path | None = None, *, max_side: int = 1600) -> Path:
    import cv2

    folder = Path(folder)
    items: list[dict[str, Any]] = []
    kinds: set[str] = set()
    for path in sorted(folder.glob("*.sld.json"), key=lambda p: p.name.lower()):
        stem = path.name.removesuffix(".sld.json")
        doc = json.loads(path.read_text(encoding="utf-8"))
        if doc.get("version") != "1" or "elements" not in doc:
            continue  # an SLD document 1.0 from an earlier run: convert the drawing again
        image = None
        u = sld_doc.gridplan(doc).get("underlay")
        if u and (folder / u["href"]).is_file():
            img = cv2.imread(str(folder / u["href"]))
            if img is not None:
                f = min(1.0, max_side / max(img.shape[:2]))
                if f < 1:
                    img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
                ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
                image = "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode() if ok else None
        report = _load(folder, stem, ".report.json") or {}
        sc = scene(doc)
        kinds |= {x["kind"] for x in sc["symbols"]}
        items.append({
            "name": stem, "title": (doc.get("meta") or {}).get("title"), "scene": sc, "underlay": u, "image": image,
            "summary": report.get("summary", {}), "issues": report.get("issues", []),
            "overlay": report.get("sld_overlay"), "errors": report.get("sld_errors", []),
        })  # fmt: skip
    glyphs = {k: sld_doc.symbols()[k]["svg"] for k in sorted(kinds)}
    html = _PAGE.replace("/*DATA*/null", json.dumps(items).replace("</", "<\\/")).replace(
        "/*KINDS*/null", json.dumps(glyphs).replace("</", "<\\/")
    )
    target = Path(out) if out else folder / "sld-view.html"
    target.write_text(html, encoding="utf-8")
    return target


_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>SLD Over Drawings</title>
<style>
:root { --bg:#f6f7f9; --panel:#fff; --ink:#1f2a37; --muted:#667085; --line:#d9dde5; --accent:#1a8754; --open:#c2410c; --extra:#7c3aed; }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--ink); font:14px/1.4 system-ui,"Segoe UI",sans-serif; }
.app { display:grid; grid-template-columns:280px 1fr 300px; height:100vh; }
aside, .side { background:var(--panel); overflow:auto; border-right:1px solid var(--line); }
.side { border-right:0; border-left:1px solid var(--line); padding:12px 14px; }
h1 { font-size:15px; margin:14px 14px 2px; } .sub { color:var(--muted); font-size:12px; margin:0 14px 10px; }
.item { padding:8px 14px; border-top:1px solid var(--line); cursor:pointer; } .item:hover { background:#f1f9f4; }
.item.on { background:#e6f4ec; border-left:3px solid var(--accent); padding-left:11px; }
.item b { display:block; font-size:13px; word-break:break-all; } .item small { color:var(--muted); }
main { position:relative; overflow:hidden; background:#fbfcfd; }
.bar { position:absolute; left:10px; bottom:10px; z-index:2; display:flex; gap:12px; align-items:center; background:var(--panel);
  border:1px solid var(--line); border-radius:8px; padding:6px 10px; font-size:13px; }
.bar button { border:1px solid var(--line); background:#fff; border-radius:6px; padding:3px 9px; cursor:pointer; }
svg#c { width:100%; height:100%; display:block; cursor:grab; } svg#c.drag { cursor:grabbing; }
.sym [stroke] { vector-effect:non-scaling-stroke; stroke-width:1.5; stroke-linecap:round; stroke-linejoin:round; }
.sym [stroke="black"] { stroke:var(--ink); } .sym [fill="black"] { fill:var(--ink); } .sym text { fill:var(--ink); }
.open [stroke="black"] { stroke:var(--open); } .open [fill="black"], .open text { fill:var(--open); }
.extra [stroke="black"] { stroke:var(--extra); } .extra [fill="black"], .extra text { fill:var(--extra); }
.wire { fill:none; stroke:#1565c0; stroke-width:1.8; } .bus { stroke:var(--ink); stroke-width:5; stroke-linecap:square; }
.lbl { font-size:10px; fill:#334155; paint-order:stroke; stroke:#fff; stroke-width:3px; }
h2 { font-size:12px; margin:14px 0 6px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); }
.issue { border-left:3px solid #94a3b8; padding:3px 8px; margin:4px 0; font-size:12px; } .issue.error { border-color:#dc2626; } .issue.warning { border-color:#d97706; }
.legend span { display:inline-flex; gap:4px; align-items:center; margin-right:8px; color:var(--muted); font-size:12px; }
.legend i { width:14px; height:3px; display:inline-block; }
@media (max-width:900px) { .app { grid-template-columns:1fr; grid-template-rows:auto 60vh auto; height:auto; } aside { max-height:30vh; } }
</style></head><body>
<div class="app">
  <aside><h1>SLD over drawings</h1><p class="sub">gridwright-vision output: the digital SLD (SLD document 2.0) laid over the drawing it was read from.</p><div id="list"></div></aside>
  <main>
    <svg id="c"><g id="vp"></g></svg>
    <div class="bar">
      <label>Drawing <input id="op" type="range" min="0" max="100" value="45"></label>
      <label><input id="lb" type="checkbox" checked> Labels</label>
      <button id="fit">Fit</button>
      <span class="legend"><span><i style="background:#1565c0"></i>wire</span><span><i style="background:#1f2a37;height:5px"></i>busbar</span><span><i style="background:#c2410c"></i>open</span><span><i style="background:#7c3aed"></i>drawing-only</span></span>
    </div>
  </main>
  <div class="side" id="side"></div>
</div>
<script>
const DATA = /*DATA*/null, KINDS = /*KINDS*/null, NS = 'http://www.w3.org/2000/svg';
const $ = (id) => document.getElementById(id);
const el = (tag, attrs, parent) => { const e = document.createElementNS(NS, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); parent && parent.appendChild(e); return e; };
const esc = (s) => String(s ?? '').replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));
let cur = 0, view = { x: 0, y: 0, k: 1 }, box = [0, 0, 100, 100];
$('list').innerHTML = DATA.map((d, i) => `<div class="item" data-i="${i}"><b>${esc(d.name)}</b><small>${d.scene.symbols.length} symbols · ${d.scene.wires.length} wires · conf ${d.summary.mean_confidence ?? '-'}${d.errors.length ? ' · ' + d.errors.length + ' SLD errors' : ''}</small></div>`).join('') || '<p class="sub">No SLD document 2.0 (*.sld.json) in this folder.</p>';
$('list').onclick = (e) => { const it = e.target.closest('.item'); if (it) show(+it.dataset.i); };
function show(i) {
  cur = i; document.querySelectorAll('.item').forEach((x) => x.classList.toggle('on', +x.dataset.i === i));
  const item = DATA[i], sc = item.scene, vp = $('vp'); vp.innerHTML = '';
  const u = item.underlay, xs = [], ys = [];
  if (item.image && u) el('image', { href: item.image, x: u.at[0], y: u.at[1], width: u.width * u.scale, height: u.height * u.scale, opacity: $('op').value / 100, id: 'ul', preserveAspectRatio: 'none' }, vp);
  for (const w of sc.wires) { el('polyline', { class: 'wire', points: w.points.map((q) => q.join(',')).join(' ') }, vp); w.points.forEach((q) => { xs.push(q[0]); ys.push(q[1]); }); }
  for (const b of sc.buses) { el('line', { class: 'bus', x1: b.line[0], y1: b.line[1], x2: b.line[2], y2: b.line[3] }, vp); xs.push(b.line[0], b.line[2]); ys.push(b.line[1], b.line[3]); }
  for (const j of sc.dots) el('circle', { cx: j[0], cy: j[1], r: 2.5, fill: '#1f2a37' }, vp);
  const labels = el('g', { id: 'labels', display: $('lb').checked ? null : 'none' }, null);
  for (const e of sc.symbols) {
    const cls = ['sym', 'k-' + e.kind]; if (e.open) cls.push('open'); if (!e.ref) cls.push('extra');
    const g = el('g', { class: cls.join(' '), transform: `translate(${e.at[0]} ${e.at[1]}) rotate(${e.rot}) scale(${e.mirror ? -e.scale : e.scale} ${e.scale})` }, vp);
    g.innerHTML = KINDS[e.kind] || '';
    el('title', {}, g).textContent = `${e.kind}${e.name ? ': ' + e.name : ''}${e.ref ? '' : ' (drawing-only)'}${e.note ? ' · ' + e.note : ''}`;
    const t = el('text', { class: 'lbl', x: e.label[0], y: e.label[1] }, labels); t.textContent = e.name;
    xs.push(e.at[0], e.label[0]); ys.push(e.at[1], e.label[1]);
  }
  for (const b of sc.buses) { const t = el('text', { class: 'lbl', x: Math.min(b.line[0], b.line[2]), y: Math.min(b.line[1], b.line[3]) - 5 }, labels); t.textContent = b.name; }
  vp.appendChild(labels);
  if (u) { xs.push(u.at[0], u.at[0] + u.width * u.scale); ys.push(u.at[1], u.at[1] + u.height * u.scale); }
  box = xs.length ? [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)] : [0, 0, 100, 100];
  side(item); fit();
}
function side(item) {
  const s = item.summary, sev = { error: 0, warning: 1, info: 2 };
  const issues = [...item.issues].sort((a, b) => (sev[a.severity] ?? 3) - (sev[b.severity] ?? 3));
  const o = item.overlay, sc = item.scene;
  $('side').innerHTML = `<h2>${esc(item.title || item.name)}</h2><div>${s.devices ?? '-'} devices · ${s.nodes ?? '-'} nodes · mean confidence ${s.mean_confidence ?? '-'}</div>
    <div>${sc.symbols.filter((x) => !x.ref).length} drawing-only symbols${o && o.pins ? ` · pins ${o.mean_px} px off the ink on average (max ${o.max_px})` : ''}</div>
    ${sc.unplaced.length ? `<div class="issue warning">Not placed (the editor lays them out): ${esc(sc.unplaced.join(', '))}</div>` : ''}
    ${item.errors.map((x) => `<div class="issue error">${esc(x)}</div>`).join('')}
    <h2>Issues (${issues.length})</h2>` + (issues.map((x) => `<div class="issue ${x.severity}">${esc(x.message)}</div>`).join('') || '<div>none</div>');
}
const svg = $('c');
const apply = () => $('vp').setAttribute('transform', `translate(${view.x} ${view.y}) scale(${view.k})`);
function fit() { const r = svg.getBoundingClientRect(), w = box[2] - box[0] || 1, h = box[3] - box[1] || 1; view.k = Math.min((r.width - 60) / w, (r.height - 90) / h);
  view.x = (r.width - w * view.k) / 2 - box[0] * view.k; view.y = (r.height - 40 - h * view.k) / 2 - box[1] * view.k; apply(); }
svg.addEventListener('wheel', (e) => { e.preventDefault(); const r = svg.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top, f = Math.exp(-e.deltaY * 0.0015);
  view.x = mx - (mx - view.x) * f; view.y = my - (my - view.y) * f; view.k *= f; apply(); }, { passive: false });
let drag = null;
svg.addEventListener('pointerdown', (e) => { drag = { x: e.clientX - view.x, y: e.clientY - view.y }; svg.classList.add('drag'); });
addEventListener('pointermove', (e) => { if (drag) { view.x = e.clientX - drag.x; view.y = e.clientY - drag.y; apply(); } });
addEventListener('pointerup', () => { drag = null; svg.classList.remove('drag'); });
$('fit').onclick = fit; addEventListener('resize', fit);
$('op').oninput = (e) => { const u = $('ul'); u && u.setAttribute('opacity', e.target.value / 100); };
$('lb').onchange = (e) => { const g = $('labels'); g && g.setAttribute('display', e.target.checked ? 'inline' : 'none'); };
if (DATA.length) show(0);
</script></body></html>
"""
