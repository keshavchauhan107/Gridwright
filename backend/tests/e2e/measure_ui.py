"""Measure the built web app in Chrome: startup, selecting a feeder, redrawing and memory, by network size.

Not a test (pytest does not collect it). From ``backend``, after ``npm run build`` in ``frontend``::

    uv run python -m tests.e2e.measure_ui
    uv run python -m tests.e2e.measure_ui --build before=C:/builds/old --build after=../frontend/dist/gridwright/browser

Every run opens a fresh browser profile on an in-memory workspace of synthetic feeders. Requests to other hosts are
blocked and the basemap is off, so only the app is measured. Startup is throttled to ``--mbps`` with 40 ms of latency;
everything after it is not. Several builds take turns, so a busy computer slows all of them alike. Compare the figures
of one run with each other: absolute times depend on the computer and on what else it is doing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import uvicorn
from playwright.async_api import Browser, async_playwright

from gridwright.config import PROJECT_DIR
from gridwright.domain.hierarchy import Feeder, Hierarchy
from gridwright.formats.nahb import NahbDocument
from gridwright.importers.cyme import InMemorySource, import_cyme_sources
from gridwright.main import create_app
from gridwright.store.memory import MemoryStore
from tests import conftest
from tests.e2e.test_ui import STATIC, _free_port
from tests.fixtures.cyme_tables import EQUIPMENT_TABLES, NETWORK_TABLES

#: name -> (feeders, distribution transformers on each, and on the two that are selected)
SIZES = {"small": (5, 20, 20), "medium": (40, 60, 150), "large": (150, 100, 600)}
METRICS = {
    "startup_kb": "JS and CSS at startup (kB, compressed)",
    "first_paint_ms": "First paint (ms)",
    "usable_ms": "Network drawn on the map (ms)",
    "select_ms": "Select a feeder (ms)",
    "redraw_ms": "Zoom in on the whole network (ms)",
    "heap_mb": "JavaScript memory (MB)",
}
# a source's data is what the app handed the map; loaded() is true once the map has drawn it
JS = """
window.gwMap = () => document.querySelector('app-map-view .map')?.maplibre;
window.gwDrawn = (source, text) => {
  const map = gwMap(), data = map?.getSource?.(source)?.serialize?.().data;
  const first = data?.features?.find((f) => !text || JSON.stringify(f.properties).includes(text));
  return !!first && map.loaded() && !map.isMoving();
};
window.gwUntil = (done) => new Promise((resolve) => {
  const look = () => (done() ? resolve(performance.now()) : requestAnimationFrame(look));
  look();
});
"""
STARTUP = """async () => {
  const usable_ms = await gwUntil(() => gwDrawn('gridplan-overview'));
  const files = performance.getEntriesByType('resource').filter((r) => /\\.(js|css)$/.test(new URL(r.name).pathname));
  return { usable_ms, startup_kb: files.reduce((sum, r) => sum + r.encodedBodySize, 0) / 1000,
    first_paint_ms: performance.getEntriesByName('first-contentful-paint')[0]?.startTime ?? null };
}"""
SELECT = """async (feeder) => {
  const from = performance.now();
  void gridplanUi.apply([{ type: 'focus_feeder', feeder, view: 'geo' }]);
  return await gwUntil(() => gridplanUi.state().feeder === feeder && gwDrawn('gridplan-active', feeder)) - from;
}"""
REDRAW = """async () => {
  const map = gwMap(), times = [];
  map._fadeDuration = 0; // labels fade in over 300 ms, which would hide the drawing time
  const show = async (camera) => {
    const from = performance.now();
    const idle = new Promise((resolve) => map.once('idle', resolve));
    map.jumpTo(camera);
    await idle;
    return performance.now() - from;
  };
  const points = map.getSource('gridplan-overview').serialize().data.features.flatMap((f) =>
    f.geometry.type === 'LineString' ? f.geometry.coordinates : []);
  const lon = points.map((c) => c[0]).sort((a, b) => a - b), lat = points.map((c) => c[1]).sort((a, b) => a - b);
  const whole = map.cameraForBounds([[lon[0], lat[0]], [lon.at(-1), lat.at(-1)]]);
  await show(whole);
  for (const step of [1, 2, 3]) times.push(await show({ center: whole.center, zoom: whole.zoom + step }));
  return times.sort((a, b) => a - b)[1];
}"""


def workspace(size: str) -> tuple[NahbDocument, list[str]]:
    """Synthetic feeders around one substation, and the codes of the two that are selected."""
    feeders, transformers, selected = SIZES[size]
    source = import_cyme_sources(InMemorySource(EQUIPMENT_TABLES), InMemorySource(NETWORK_TABLES))
    lon, lat = conftest.STATION.location or (0.0, 0.0)
    records, networks = [], []
    for i in range(feeders):
        count = selected if i < 2 else transformers
        built = conftest.build(
            source.library,
            name=f"Feeder {i}",
            feeder_code=f"PERF-11KV-{i:06d}",
            dt_count=count,
            trunk_length_m=min(30_000, 100 * count),
            start=(lon, lat + 0.004 * i),
            destination=(lon + 0.001 * count, lat + 0.004 * i),
        )
        networks.append(built.network)
        records.append(
            Feeder(code=built.network.feeder_code, name=f"Feeder {i}", substation_code=conftest.STATION.code)
        )
    places = source.hierarchy.model_dump(exclude={"feeders"})
    return (
        NahbDocument(
            hierarchy=Hierarchy(**places, feeders=records), networks=networks, equipment=source.library
        ),
        [f.code for f in records[:2]],
    )


def serve(document: NahbDocument, static: Path) -> tuple[str, uvicorn.Server]:
    """The address of a server that has finished starting (the map overview and the knowledge index are built)."""
    folder = Path(tempfile.mkdtemp(prefix="gridwright-measure-"))
    port = _free_port()
    settings = conftest.test_settings.__wrapped__(folder).model_copy(  # type: ignore[attr-defined]
        update={"static_dir": static, "port": port, "log_level": "WARNING"}
    )
    app = create_app(settings, MemoryStore(document=document), seed=False)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not (server.started and app.state.services.extras["warmup"].done()):
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}", server


async def measure(browser: Browser, url: str, codes: list[str], mbps: float) -> dict[str, float]:
    context = await browser.new_context(viewport={"width": 1366, "height": 768}, reduced_motion="reduce")
    await context.route(
        lambda address: not address.startswith((url, "blob:", "data:")), lambda route: route.abort()
    )
    await context.add_init_script(
        "localStorage.setItem('gridplan.mapSettings', JSON.stringify({ basemap: 'none' }));" + JS
    )
    page = await context.new_page()
    page.set_default_timeout(60_000)
    chrome = await context.new_cdp_session(page)
    await chrome.send("Network.enable")
    speed = {"offline": False, "latency": 40, "uploadThroughput": -1}
    await chrome.send(
        "Network.emulateNetworkConditions", {**speed, "downloadThroughput": mbps * 1_000_000 / 8}
    )
    await page.goto(f"{url}/?uiHook=1", wait_until="commit")
    out: dict[str, float] = await page.evaluate(STARTUP)
    await page.wait_for_function("window.gridplanUi")
    await chrome.send("Network.emulateNetworkConditions", {**speed, "latency": 0, "downloadThroughput": -1})
    out["select_ms"] = statistics.mean([await page.evaluate(SELECT, code) for code in reversed(codes)])
    out["redraw_ms"] = await page.evaluate(REDRAW)
    await chrome.send("HeapProfiler.collectGarbage")
    await chrome.send("Performance.enable")
    figures = (await chrome.send("Performance.getMetrics"))["metrics"]
    out["heap_mb"] = next(m["value"] for m in figures if m["name"] == "JSHeapUsedSize") / 1_000_000
    await context.close()
    return out


async def main(builds: dict[str, Path], sizes: list[str], runs: int, mbps: float) -> dict[str, Any]:
    results: dict[str, Any] = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        warm = True  # the first page of a new browser is slower: load one without counting it
        for size in sizes:
            document, codes = workspace(size)
            sections = sum(len(n.sections) for n in document.networks)
            print(f"\n{size}: {len(document.networks)} feeders, {sections:,} sections", flush=True)
            servers = {name: serve(document, static) for name, static in builds.items()}
            taken: dict[str, list[dict[str, float]]] = {name: [] for name in builds}
            if warm:
                await measure(browser, next(iter(servers.values()))[0], codes, mbps)
                warm = False
            for run in range(runs):
                order = list(builds) if run % 2 == 0 else list(reversed(builds))
                for name in order:
                    taken[name].append(await measure(browser, servers[name][0], codes, mbps))
            for _, server in servers.values():
                server.should_exit = True
            middle = {
                name: {m: statistics.median(r[m] for r in rows) for m in METRICS}
                for name, rows in taken.items()
            }
            results[size] = {
                "feeders": len(document.networks),
                "sections": sections,
                "runs": taken,
                "median": middle,
            }
            print(f"| {'Median of ' + str(runs):40} | " + " | ".join(f"{name:>16}" for name in builds) + " |")
            for m, label in METRICS.items():
                cells = []
                for name in builds:
                    values = [r[m] for r in taken[name]]
                    cells.append(f"{middle[name][m]:.0f} ({min(values):.0f}-{max(values):.0f})")
                print(f"| {label:40} | " + " | ".join(f"{c:>16}" for c in cells) + " |", flush=True)
        await browser.close()
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--build", action="append", default=[], metavar="NAME=FOLDER", help="a built app")
    parser.add_argument("--size", action="append", choices=list(SIZES), help="default: all three")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--mbps", type=float, default=10.0, help="download speed during startup")
    parser.add_argument("--json", type=Path, default=PROJECT_DIR / ".run" / "audit" / "d3-measure.json")
    a = parser.parse_args()
    chosen = {k: Path(v).resolve() for k, _, v in (b.partition("=") for b in a.build)} or {"built": STATIC}
    for name, folder in chosen.items():
        if not (folder / "index.html").is_file():
            parser.error(f"{name}: no index.html in {folder}")
    started = time.time()
    out = asyncio.run(main(chosen, a.size or list(SIZES), a.runs, a.mbps))
    a.json.parent.mkdir(parents=True, exist_ok=True)
    a.json.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(f"\n{time.time() - started:.0f} s. Every run: {a.json}")
