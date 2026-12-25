"""Build the platform test set: for every feeder of a running Gridwright, the single-line diagram exactly
as the SLD editor exports it (SVG, and PNG at a scale) with its expected output (the feeder's network and SLD
document). Reads only: GET requests and the editor's export in a browser.

    python tools/export_platform_slds.py --base http://127.0.0.1:8010 -o data/platform --scale 2

Needs Playwright with Chrome (the backend's venv has it). Output per feeder ``<code>``:
``<code>.svg``, ``<code>.png`` (pixels only, like a screenshot), ``<code>.export.png`` (the editor's PNG export,
carrying its diagram), ``<code>.gold.network.json``, ``<code>.gold.sld.json``.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import urllib.request
from pathlib import Path

from playwright.async_api import async_playwright

RASTER = """async ([svg, scale]) => {
  const url = URL.createObjectURL(new Blob([svg], { type: 'image/svg+xml;charset=utf-8' }));
  const img = new Image();
  await new Promise((ok, bad) => { img.onload = ok; img.onerror = bad; img.src = url; });
  let s = scale;
  const cap = 16000;  // canvas side limit
  if (img.naturalWidth * s > cap || img.naturalHeight * s > cap) s = Math.min(cap / img.naturalWidth, cap / img.naturalHeight);
  const c = document.createElement('canvas');
  c.width = Math.round(img.naturalWidth * s); c.height = Math.round(img.naturalHeight * s);
  const ctx = c.getContext('2d'); ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, c.width, c.height);
  ctx.drawImage(img, 0, 0, c.width, c.height);
  URL.revokeObjectURL(url);
  return [c.toDataURL('image/png'), s, c.width, c.height];
}"""


def get(url: str):
    with urllib.request.urlopen(url, timeout=120) as r:
        return json.load(r)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8010")
    ap.add_argument("-o", "--out", default="data/platform")
    ap.add_argument("--scale", type=float, default=2.0)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    api = a.base.rstrip("/") + "/api/v1"
    overview = get(f"{api}/feeders/overview/geojson")
    codes = sorted({f["properties"].get("feeder") for f in overview["features"] if f["properties"].get("feeder")})
    if a.only:
        codes = [c for c in codes if c in a.only.split(",")]
    index = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome")
        page = await browser.new_page(viewport={"width": 1400, "height": 900})
        await page.goto(a.base)
        await page.locator(".segmented button", has_text="Schematic").click()
        await page.wait_for_timeout(800)
        if not await page.locator("app-sld-view .sld-host").count():
            await page.locator("app-layers-panel .feeder .box").first.click()
        await page.wait_for_function("() => document.querySelector('app-sld-view .sld-host')?.sld?.api", timeout=60000)
        for code in codes:
            view = get(f"{api}/feeders/{code}/sld")
            network = get(f"{api}/feeders/{code}/network")
            doc = view["diagram"]
            svg = await page.evaluate(
                "(doc) => { const a = document.querySelector('app-sld-view .sld-host').sld.api; a.setDiagram(doc); return a.exportSvg(); }",
                doc,
            )
            data, scale, w, h = await page.evaluate(RASTER, [svg, a.scale])
            (out / f"{code}.svg").write_text(svg, encoding="utf-8")
            # pixels only (a screenshot): what the render reader must read
            (out / f"{code}.png").write_bytes(base64.b64decode(data.split(",", 1)[1]))
            # the editor's own PNG export, which carries its diagram (png-embed.ts)
            exported = await page.evaluate(
                """async (scale) => { const a = document.querySelector('app-sld-view .sld-host').sld.api;
                    const b = new Uint8Array(await (await a.exportPng(scale)).arrayBuffer()); let s = '';
                    for (let i = 0; i < b.length; i += 32768) s += String.fromCharCode(...b.subarray(i, i + 32768));
                    return btoa(s); }""",
                a.scale,
            )
            (out / f"{code}.export.png").write_bytes(base64.b64decode(exported))
            (out / f"{code}.gold.network.json").write_text(json.dumps(network), encoding="utf-8")
            (out / f"{code}.gold.sld.json").write_text(json.dumps(doc), encoding="utf-8")
            row = {"code": code, "elements": len(doc["elements"]), "buses": len(doc["buses"]), "wires": len(doc["wires"]), "scale": scale, "px": [w, h]}
            index.append(row)
            print(row, flush=True)
        await browser.close()
    (out / "index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
