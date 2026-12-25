"""Director mode without Playwright MCP: open the app, apply UI actions through the test hook, screenshot each overlay.

Runs with any Python that has ``playwright`` (the backend's dev environment does):

    ~/.venvs/gridwright/Scripts/python.exe tools/ui_walkthrough.py <study_id> \
        --app http://127.0.0.1:8010 --out var/results/<study_id>

The same actions the chat agent sends (``show_overlay``) are applied with ``window.gridplanUi.apply`` (the app must
be opened with ``?uiHook=1``). Every overlay the study offers is shown in turn through the legend chips and
captured. Prints the hook state, what MapLibre rendered and any console errors as JSON.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from playwright.async_api import async_playwright


async def walk(app: str, study_id: str, out: Path, feeder: str | None, level: float | None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {"study_id": study_id, "screens": [], "console_errors": []}
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": 1600, "height": 1000})
        page.on("console", lambda m: report["console_errors"].append(m.text) if m.type == "error" else None)
        await page.goto(f"{app.rstrip('/')}/?uiHook=1")
        await page.wait_for_function("() => !!window.gridplanUi", timeout=60_000)
        action = {"type": "show_overlay", "study_id": study_id}
        if feeder:
            action["feeder"] = feeder
        if level is not None:
            action["level"] = level
        await page.evaluate("(a) => window.gridplanUi.apply(a)", [action])
        await page.wait_for_selector("[data-testid=study-legend]", timeout=60_000)
        chips = await page.eval_on_selector_all("[data-testid^=overlay-chip-]", "els => els.map(e => e.dataset.testid)")
        names = [c.removeprefix("overlay-chip-") for c in chips] or [
            await page.get_attribute("[data-testid=study-legend]", "data-overlay")
        ]
        for name in names:
            if chips:
                await page.click(f"[data-testid=overlay-chip-{name}]")
            await page.wait_for_selector(f"[data-testid=study-legend][data-overlay={name}]", timeout=30_000)
            await page.wait_for_timeout(1500)  # let MapLibre paint
            shot = out / f"{name}.png"
            await page.screenshot(path=str(shot))
            rendered = await page.evaluate(
                """() => document.querySelector('.map').maplibre.queryRenderedFeatures(
                    {layers: ['gridplan-study-sections', 'gridplan-study-points', 'gridplan-study-markers']}).length"""
            )
            legend = (await page.inner_text("[data-testid=study-legend]")).split("\n")[0:2]
            report["screens"].append({"overlay": name, "file": str(shot), "rendered": rendered, "legend": legend})
        if await page.query_selector("[data-testid=study-row-0]"):
            report["table_rows"] = await page.eval_on_selector_all("[data-testid^=study-row-]", "els => els.length")
            await page.click("[data-testid=study-row-0]")
            await page.wait_for_timeout(2000)
            shot = out / "table-row-0.png"
            await page.screenshot(path=str(shot))
            report["screens"].append({"overlay": "table row 0 (fly + highlight)", "file": str(shot)})
        report["state"] = await page.evaluate("() => window.gridplanUi.state()")
        await browser.close()
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("study_id")
    ap.add_argument("--app", default="http://127.0.0.1:8010")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--feeder", default=None)
    ap.add_argument("--level", type=float, default=None)
    a = ap.parse_args()
    out = a.out or Path(__file__).resolve().parents[1] / "var" / "results" / a.study_id
    print(json.dumps(asyncio.run(walk(a.app, a.study_id, out, a.feeder, a.level)), indent=1))


if __name__ == "__main__":
    main()
