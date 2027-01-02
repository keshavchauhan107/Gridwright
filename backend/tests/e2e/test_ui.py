"""Browser end-to-end test: real backend + built Angular app + Chrome (Playwright).

Skipped when Playwright, Chrome or the built frontend (``npm run build`` in frontend) is missing. With
``GRIDWRIGHT_E2E_REQUIRED=1``, as in CI, a missing part fails the run instead.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import re
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import NoReturn

import pytest
import uvicorn

from gridwright.config import PROJECT_DIR, Settings
from gridwright.main import create_app
from gridwright.store.memory import MemoryStore
from tests.fixtures.study_service import FakeStudy

STATIC = PROJECT_DIR / "frontend" / "dist" / "gridwright" / "browser"
REQUIRED = os.environ.get("GRIDWRIGHT_E2E_REQUIRED") == "1"
playwright = (
    importlib.import_module("playwright.async_api")
    if REQUIRED
    else pytest.importorskip("playwright.async_api")
)
pytestmark = pytest.mark.e2e


def _unavailable(reason: str) -> NoReturn:
    if REQUIRED:
        pytest.fail(reason, pytrace=False)
    pytest.skip(reason)


@pytest.fixture(autouse=True)
def _built_frontend() -> None:
    if not (STATIC / "index.html").is_file():
        _unavailable("frontend not built (npm run build in frontend)")


async def _chrome(p: playwright.Playwright) -> playwright.Browser:
    try:
        return await p.chromium.launch(channel="chrome", headless=True)
    except playwright.Error as exc:
        _unavailable(f"Chrome not available: {exc}")


HIERARCHY = "app-side-drawer app-layers-panel"  # left drawer (Hierarchy | Properties); collapses to a tab


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def serving(settings: Settings, store: MemoryStore) -> Iterator[str]:
    """The app with the built frontend on a free port."""
    port = _free_port()
    settings = settings.model_copy(update={"static_dir": STATIC, "port": port})
    config = uvicorn.Config(
        create_app(settings, store, seed=False), host="127.0.0.1", port=port, log_level="warning"
    )
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.time() + 30
    while not srv.started and time.time() < deadline:
        time.sleep(0.1)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        srv.should_exit = True
        thread.join(timeout=10)


@pytest.fixture
def server(test_settings: Settings, seeded_store: MemoryStore) -> Iterator[str]:
    with serving(test_settings, seeded_store) as url:
        yield url


async def test_map_toolbar(server: str) -> None:
    async with playwright.async_playwright() as p:
        browser = await _chrome(p)
        page = await browser.new_page(viewport={"width": 1600, "height": 800})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.goto(server, wait_until="networkidle")

        # Map controls on the right; network tools in a bar (SLD-toolbar style) opened from its "Tools" chip; the
        # left drawer (Hierarchy | Properties) collapses to an edge tab, like the assistant on the right
        assert await page.locator("app-toolbar").count() == 0
        # the map's toolbars are the SLD editor's: bottom tools (Select, Pan, Busbar, Junction, Place, Wire, Export, Undo)
        # and the bottom-right view bar; Place opens the Library in the left drawer
        bar = page.locator("app-map-toolbar")
        await bar.locator("[data-tool='select'] button").wait_for(timeout=20000)
        assert (
            await bar.locator("[data-tool]").count() == 7
        )  # select, pan, busbar, junction, place, wire, export
        assert await page.locator("app-map-view-toolbar button").count() == 5
        assert (
            await page.locator(".tools button").count() == 6
        )  # re-centre, reset, locate, import SLD, settings, validate
        await page.locator("[data-testid=recenter]").click()
        # the bottom toolbar folds into a "Tools" chip and comes back
        await bar.locator("[data-testid=toolbar-collapse] button").click()
        await bar.locator("[data-testid=toolbar-chip]").click()
        await bar.locator("[data-tool='select'] button").wait_for()
        await bar.locator("[data-tool='place'] button").click()
        # exactly the Schematic view's library panel; a symbol with a map device arms its map tool
        await page.locator("app-map-library sld-library-popover").wait_for()
        await page.locator("app-map-library li[data-kind=fuse]").click()
        await bar.locator("[data-sld-tool-hint]", has_text="Fuse").wait_for()
        await page.keyboard.press("Escape")
        await page.keyboard.press("v")
        await page.locator("app-side-drawer [data-tab=hierarchy]").click()
        await page.locator(HIERARCHY).wait_for()
        await page.locator("button[aria-label='Hide the side panel']").click()
        await page.locator(".edge-tab.left", has_text="Network").click()
        await page.locator("button[aria-label='Hide the side panel']").wait_for()
        assert "layers visible" in (await page.locator(".status").inner_text())

        assert not errors, errors
        await browser.close()


@pytest.fixture(params=[(1600, 800), (768, 1024), (390, 844)], ids=["desktop", "tablet", "phone"])
async def chat_page(server: str, request: pytest.FixtureRequest) -> AsyncIterator[playwright.Page]:
    """Open an independent workspace for each workflow and screen size."""
    width, height = request.param
    async with playwright.async_playwright() as p:
        browser = await _chrome(p)
        page = await browser.new_page(viewport={"width": width, "height": height})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            await page.goto(server, wait_until="domcontentloaded")
            if width < 1260:
                nav = page.get_by_role("navigation", name="Workspace")
                await nav.get_by_role("button", name="Chat").click()
            await page.locator("app-composer textarea").wait_for()
            yield page
            assert not errors, errors
        finally:
            await browser.close()


async def test_chat_creates_schematic(chat_page: playwright.Page) -> None:
    page = chat_page
    await playwright.expect(page.locator("app-welcome-screen li button")).to_have_count(6)
    composer = page.locator("app-composer textarea")
    await composer.fill("create a connectivity only feeder from RIVERSIDE GRID with 6 DTs named E2E ONE")
    await composer.press("Enter")
    await page.locator("app-user-message .bubble", has_text="E2E ONE").wait_for()
    await page.locator("app-assistant-message", has_text="Created draft feeder").wait_for()
    action = page.locator("app-assistant-message button.gp-btn.map")
    await playwright.expect(action).to_have_text("Show schematic")
    nav = page.get_by_role("navigation", name="Workspace")
    if await nav.is_visible():
        await nav.get_by_role("button", name="Schematic").click()
    await page.locator(".segmented button.on", has_text="Schematic").wait_for()
    await page.locator(".status .feeder", has_text="E2E ONE").wait_for()
    if not await nav.is_visible():
        await page.get_by_text("Load flow", exact=True).first.click()
        metrics = page.locator("app-assistant-message").nth(1).locator(".gp-metrics")
        await playwright.expect(metrics).to_contain_text("3.9 A")
        await playwright.expect(metrics).to_contain_text("6.618 W")
        await page.locator(".segmented button", has_text="Map").click()
        await playwright.expect(action.last).to_have_text("Show schematic")
        await action.last.click()
        await page.locator(".segmented button.on", has_text="Schematic").wait_for()


async def test_chat_photo_upload(chat_page: playwright.Page) -> None:
    page = chat_page
    await page.set_input_files("app-composer input[type=file]", files=[PHOTO])
    await page.locator("app-composer li.ready").wait_for()
    await page.get_by_role("button", name="Send", exact=True).click()
    photo = page.locator("app-user-message .photos img")
    await playwright.expect(photo).to_have_attribute("alt", PHOTO["name"])
    await photo.wait_for()
    await page.locator("app-assistant-message").wait_for()
    await playwright.expect(page.locator("app-composer li.ready")).to_have_count(0)


async def test_chat_history_and_new_chat(chat_page: playwright.Page, server: str) -> None:
    page = chat_page
    prompt = "List feeders of RIVERSIDE GRID"
    response = await page.request.post(
        f"{server}/api/v1/chat/threads/new/messages?stream=false", data={"content": prompt}
    )
    assert response.ok, response.status
    history = page.get_by_role("button", name="Chat history", exact=True)
    await history.click()
    await page.locator("app-thread-list button.title", has_text=prompt).click()
    await page.locator("app-user-message .bubble", has_text=prompt).wait_for()
    await page.locator("app-assistant-message").wait_for()
    await history.click()
    await page.locator("app-thread-list .row.selected", has_text=prompt).wait_for()
    await page.locator("app-chat-sidebar button.new").click()
    await page.locator("app-welcome-screen").wait_for()
    await playwright.expect(page.locator("app-user-message")).to_have_count(0)


async def test_toolbar_hit_targets(server: str) -> None:
    """Both panels open. A visible toolbar can still intercept another toolbar's clicks."""
    async with playwright.async_playwright() as p:
        browser = await _chrome(p)
        page = await browser.new_page(viewport={"width": 1600, "height": 800})
        await page.goto(server, wait_until="domcontentloaded")
        await page.locator(HIERARCHY).get_by_text("FEEDER ONE", exact=True).first.click()
        for view, selector in [
            ("Map", "app-map-toolbar, app-map-view-toolbar"),
            ("Schematic", "sld-floating-toolbar, sld-view-toolbar"),
        ]:
            if view == "Schematic":
                await page.locator(".segmented button", has_text=view).click()
            controls = page.locator(selector).locator("[role=toolbar] button:enabled")
            await controls.first.wait_for()
            for width in (1600, 1440, 1280, 1024):
                await page.set_viewport_size({"width": width, "height": 800})
                await page.wait_for_function(
                    """selector => {
                      const canvas = document.querySelector('.map-col').getBoundingClientRect();
                      const buttons = [...document.querySelectorAll(selector)]
                        .flatMap(t => [...t.querySelectorAll('[role=toolbar] button:enabled')])
                        .filter(b => b.getClientRects().length);
                      return buttons.length > 0 && buttons.every(b => {
                        const r = b.getBoundingClientRect();
                        return r.left >= canvas.left && r.right <= canvas.right &&
                          b.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
                      });
                    }""",
                    arg=selector,
                )
            await page.get_by_role("button", name="Hide the toolbar", exact=True).click()
            await page.get_by_role("button", name="Show the toolbar", exact=True).click()
            await page.set_viewport_size({"width": 1600, "height": 800})
            focus = page.get_by_role("button", name="Focus mode", exact=True)
            await focus.press("Enter")
            await page.locator(".shell.full.hier-off").wait_for()
            await focus.press("Space")
            await page.locator(".shell:not(.full):not(.hier-off)").wait_for()
        await browser.close()


async def test_compact_workspace(server: str) -> None:
    """Phone navigation and tablet drawers share one canvas, selection and chat draft."""
    async with playwright.async_playwright() as p:
        browser = await _chrome(p)
        page = await browser.new_page(viewport={"width": 390, "height": 844})
        await page.goto(server, wait_until="domcontentloaded")
        nav = page.get_by_role("navigation", name="Workspace")
        await nav.get_by_text("Network").click()
        await page.locator(HIERARCHY).get_by_text("FEEDER ONE", exact=True).first.click()
        await page.locator(".status .feeder", has_text="FEEDER ONE").wait_for()
        await page.locator(".segmented button", has_text="Schematic").click()
        await page.locator("sld-floating-toolbar button").first.wait_for()
        await nav.get_by_text("Chat").click()
        draft = page.locator("app-composer textarea")
        await draft.fill("Which feeder is selected?")
        for width in (390, 768, 1024):
            await page.set_viewport_size({"width": width, "height": 844})
            await nav.get_by_text("Network").click()
            await playwright.expect(draft).to_be_hidden()
            await playwright.expect(page.locator(HIERARCHY)).to_be_visible()
            await nav.get_by_text("Schematic").click()
            await page.wait_for_function(
                """() => {
                  const canvas = document.querySelector('.map-col');
                  return !canvas.inert && canvas.clientWidth === innerWidth;
                }"""
            )
            await page.locator(".status .feeder", has_text="FEEDER ONE").wait_for()
            await nav.get_by_text("Chat").click()
            await playwright.expect(draft).to_be_visible()
            await playwright.expect(draft).to_have_value("Which feeder is selected?")
            assert await draft.evaluate("e => e.getBoundingClientRect().right <= innerWidth")
        await draft.press("Enter")
        await page.locator("app-assistant-message").first.wait_for()
        await nav.get_by_text("Schematic").click()
        await page.locator(".segmented button", has_text="Map").click()
        await page.set_viewport_size({"width": 1280, "height": 800})
        await page.locator(".shell:not(.full):not(.hier-off)").wait_for()
        await page.locator(".status .feeder", has_text="FEEDER ONE").wait_for()
        await browser.close()


async def test_hand_drawn_sld_review(server: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Upload a drawing, resolve what the review asks for by clicking, approve: the feeder opens."""
    from gridwright.sketch.detect import StaticDetector
    from gridwright.sketch.service import SketchService
    from tests.fixtures.sketches import feeder_sketch

    sketch = feeder_sketch()
    monkeypatch.setattr(SketchService, "detector", lambda self: StaticDetector(sketch.detections))
    shots = os.environ.get("GRIDWRIGHT_E2E_SHOTS")

    async def shot(page: object, name: str) -> None:
        if shots:
            await page.screenshot(path=str(Path(shots) / f"{name}.png"))  # type: ignore[attr-defined]

    async with playwright.async_playwright() as p:
        browser = await _chrome(p)
        page = await browser.new_page(viewport={"width": 1700, "height": 900})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.goto(server, wait_until="networkidle")

        await page.locator(
            ".tools button[title^='Import an SLD'], .tools button[data-tip^='Import an SLD']"
        ).first.click()
        await page.set_input_files(
            "app-sketch-upload input[type=file]",
            files=[{"name": "sld.png", "mimeType": "image/png", "buffer": sketch.png}],
        )
        await page.fill("app-sketch-upload .row input:not([type=number])", "E2E Sketch")
        await shot(page, "1-upload")
        await page.locator("app-sketch-upload button.primary").click()
        review = page.locator("app-sketch-review")
        await review.locator(".count.error").wait_for(timeout=30000)
        assert await review.locator("svg.canvas").count() == 1  # the drawing, beside ...
        viewer = review.locator("[data-testid=sketch-sld-viewer]")
        await viewer.locator("[data-element-id]").first.wait_for(
            timeout=15000
        )  # ... the proposed SLD over it
        assert await viewer.locator(".ole-underlay-layer image").count() == 1
        assert await review.locator(".eq").count() == 9
        assert await review.locator("button.btn.primary").is_disabled()
        await shot(page, "2-review")

        # DT-1: 250 kVA has no close library item; the planner enters 630 kVA
        await review.locator(".finding.error", has_text="DT-1").click()
        kva = (
            review.locator(".attrs tr")
            .filter(has=page.locator("th", has_text=re.compile("^kVA$")))
            .locator("input")
        )
        await kva.fill("630")
        await kva.press("Tab")
        await review.locator(".attrs tr", has_text="Library equipment").locator(".badge.read").wait_for()
        await shot(page, "3-equipment")
        await review.locator("button.link", has_text="Back to the list").click()

        # the capacitor's wire crosses the switch branch: the planner says they are joined
        await review.locator(".finding.info", has_text="Lines cross").click()
        await review.locator("button.mini", has_text="They are joined").click()
        await review.locator("button.link", has_text="Back to the list").click()

        # no capacitor in the library: remove it from the sketch
        await review.locator(".finding.error", has_text="CAP").first.click()
        await review.locator("button.btn.danger").click()
        await review.locator("button.link", has_text=re.compile(r"Accept \d+ suggestions?")).click()
        await review.locator(".count.error", has_text="0 to resolve").wait_for()
        await review.locator("footer label.check", has_text="warnings").locator("input").check()
        await shot(page, "4-ready")
        await review.locator("button.btn.primary").click()
        await review.wait_for(state="detached", timeout=30000)
        await page.locator(".status .feeder", has_text="E2E SKETCH").wait_for(timeout=30000)
        # the new feeder is in the hierarchy and is the only one ticked for the SLD view
        sld_tab = page.locator("app-layers-panel .seg button", has_text="SLD")
        assert (await sld_tab.inner_text()).split() == ["SLD", "1"]
        await page.locator("app-sld-view .sld-host").wait_for()
        assert await page.locator("app-sld-view .sld-viewer-pane").count() == 0
        await asyncio.sleep(1)
        await shot(page, "5-feeder")
        assert not errors, errors
        await browser.close()


def _lazy_chunk(selector: str) -> str:
    """The script the browser loads later for a component, by the component's selector."""
    found = [f.name for f in STATIC.glob("*.js") if f'"{selector}"]' in f.read_text(encoding="utf-8")]
    assert len(found) == 1, f"{selector}: {found}"
    assert found[0] not in (STATIC / "index.html").read_text(encoding="utf-8"), f"{selector} loads at startup"
    return found[0]


async def test_a_part_that_fails_to_load_says_so(server: str) -> None:
    """Map tools and drawing import are loaded later. When that fails: a message, a working map, and a reload fixes it."""
    async with playwright.async_playwright() as p:
        browser = await _chrome(p)
        page = await browser.new_page(viewport={"width": 1366, "height": 768})
        missing = {_lazy_chunk("app-map-toolbar"), _lazy_chunk("app-sketch-upload")}

        async def scripts(route: playwright.Route) -> None:
            lost = route.request.url.rsplit("/", 1)[-1] in missing
            await (route.abort() if lost else route.continue_())

        await page.route("**/*.js", scripts)
        await page.goto(server, wait_until="networkidle")
        alert = page.locator("[role=alert]")
        await alert.filter(has_text="The map tools could not be loaded").wait_for(timeout=20000)
        assert await page.locator("app-map-view .map canvas").count() == 1

        upload = page.locator(
            ".tools button[title^='Import an SLD'], .tools button[data-tip^='Import an SLD']"
        ).first
        failed = alert.filter(has_text="The import could not be loaded")
        for _ in range(2):  # closing it gives the map back, and it can be opened again
            await upload.click()
            await failed.wait_for()
            await failed.get_by_role("button", name="Close").click()
            await failed.wait_for(state="detached")

        missing.clear()
        await page.reload(wait_until="networkidle")
        await page.locator("app-map-toolbar [data-tool='select'] button").wait_for(timeout=20000)
        await upload.click()
        await page.locator("app-sketch-upload input[type=file]").wait_for(state="attached")
        assert await alert.count() == 0
        await browser.close()


async def test_device_properties_and_equipment_picker(server: str, seeded_store: MemoryStore) -> None:
    """Click a device: its properties panel edits equipment, type and state, and removes it."""
    from gridwright.domain.enums import EquipmentType
    from gridwright.domain.equipment import Equipment

    library = await seeded_store.library()
    for id_, amps, kv in [
        ("11KV_3P_630A", 630, 11.0),
        ("33KV_3P_400A", 400, 33.0),
        ("11KV_3P_200A", 200, 11.0),
    ]:
        library.add(Equipment(type=EquipmentType.SWITCH, id=id_, rated_current_a=amps, rated_kv=kv, phases=3))

    shots = os.environ.get("GRIDWRIGHT_E2E_SHOTS")

    async def shot(page: object, name: str) -> None:
        if shots:
            await page.screenshot(path=str(Path(shots) / f"props-{name}.png"))  # type: ignore[attr-defined]

    async with playwright.async_playwright() as p:
        browser = await _chrome(p)
        page = await browser.new_page(viewport={"width": 1600, "height": 900})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        api = f"{server}/api/v1"
        spec = {
            "substation_code": "RVSD",
            "name": "E2E Props",
            "dt_count": 4,
            "rmu_count": 2,
            "mode": "schematic",
        }
        created = await page.request.post(f"{api}/feeders", data=spec)
        assert created.ok, await created.text()
        code = (await created.json())["feeder"]["code"]

        await page.goto(server, wait_until="networkidle")
        await page.locator("app-layers-panel .feeder button.open", has_text="E2E PROPS").click()
        await page.locator(".status .feeder", has_text="E2E PROPS").wait_for()

        async def click_device(type_: str) -> str:
            """Select the first device of a type on the single-line diagram (a schematic feeder opens there),
            check the editor's inspector shows its library properties, and open the full properties sheet;
            returns its id."""
            found = None
            for _ in range(20):  # the diagram arrives after the status bar updates
                found = await page.evaluate(
                    """(type) => {
                      const s = document.querySelector('app-sld-view .sld-host')?.sld;
                      const e = s?.api.getDiagram().elements.find((x) => (x.ref || '').startsWith(type + ':'));
                      if (!e) return null;
                      s.api.setSelection([e.id]);
                      return { id: e.ref.slice(type.length + 1) };
                    }""",
                    type_,
                )
                if found:
                    break
                await asyncio.sleep(0.5)
            assert found, f"no {type_} rendered"
            section = page.locator("app-sld-equipment-properties [data-role=device]")
            await section.wait_for()
            assert await section.get_attribute("data-ref") == f"{type_}:{found['id']}"
            await section.locator("app-property-form").wait_for()
            await page.locator("app-sld-equipment-properties .more").click()
            return str(found["id"])

        async def device(type_: str, id_: str) -> dict:  # type: ignore[type-arg]
            r = await page.request.get(f"{api}/feeders/{code}/devices/{type_}/{id_}")
            return await r.json() if r.ok else {}

        sw = await click_device("switch")
        sheet = page.locator("app-device-properties .sheet")
        await sheet.wait_for()
        assert "Switch" in (await sheet.locator(".kind").text_content() or "")
        await shot(page, "1-panel")

        # Library picker: searchable list grouped by kV; keyboard choose a different item
        before = (await device("switch", sw))["device"]["equipment_id"]
        await sheet.locator("app-equipment-picker .trigger").click()
        pop = page.locator("app-device-properties .pop")
        await pop.wait_for()
        assert await pop.locator(".option").count() >= 2
        assert await pop.locator(".group").count() >= 1
        await shot(page, "2-picker")
        await pop.locator("input").fill("zzz-no-such-item")
        await pop.locator(".empty").wait_for()
        await pop.locator("input").fill("")
        target = await pop.locator(".option:not(.selected) .body .id").first.inner_text()
        await pop.locator(".option", has_text=target).first.click()
        await pop.wait_for(state="detached")
        apply = sheet.locator("button.btn.primary")
        assert (await apply.inner_text()).strip() == "Apply 1 change"
        await apply.click()
        await sheet.locator("button.btn.primary", has_text="No changes").wait_for()
        after = (await device("switch", sw))["device"]["equipment_id"]
        assert after == target != before

        # Open the switch, then swap it for a fuse in place (same id, same section)
        await sheet.locator(".seg button", has_text="Open").click()
        await apply.click()
        await sheet.locator(".badge.open").wait_for()
        assert (await device("switch", sw))["device"]["state"] == "open"
        await sheet.locator(".seg button", has_text="Fuse").click()
        await sheet.locator("app-equipment-picker .trigger .id").wait_for()
        await shot(page, "3-swap")
        await apply.click()
        await sheet.locator(".kind", has_text="Fuse").wait_for()
        assert await device("switch", sw) == {}
        swapped = await device("fuse", sw)
        assert swapped["device"]["section_id"] and swapped["equipment"]["type"] == "fuse"

        # Remove asks for confirmation, then the panel closes and the device is gone
        await sheet.locator("button.btn.danger-ghost").click()
        await sheet.locator("button.btn.danger").click()
        await sheet.wait_for(state="detached")
        assert await device("fuse", sw) == {}
        assert await (await page.request.post(f"{api}/feeders/{code}/undo")).json()

        assert not errors, errors
        await browser.close()


async def test_network_hierarchy_drives_map_and_sld(server: str) -> None:
    """The Network hierarchy panel configures what each view draws: feeders grouped by where they can be drawn,
    tri-state ticks, SLD-only feeders kept off the map, several SLDs on one canvas; the chat collapses."""
    async with playwright.async_playwright() as p:
        browser = await _chrome(p)
        page = await browser.new_page(viewport={"width": 1600, "height": 900})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        api = f"{server}/api/v1"
        names = ["E2E SLD A", "E2E SLD B"]
        for name in names:
            spec = {
                "substation_code": "RVSD",
                "name": name,
                "dt_count": 3,
                "rmu_count": 1,
                "mode": "schematic",
            }
            created = await page.request.post(f"{api}/feeders", data=spec)
            assert created.ok, await created.text()

        await page.goto(server, wait_until="networkidle")
        panel = page.locator(HIERARCHY)
        groups = panel.locator(".group")
        await groups.first.wait_for()
        assert await panel.locator(".group > .row .title").all_inner_texts() == ["Map + SLD", "SLD only"]
        both, sld_only = groups.nth(0), groups.nth(1)
        group_box = lambda g: g.locator(":scope > .row .box")  # noqa: E731

        # Map view: every georeferenced feeder starts ticked; SLD-only feeders cannot be ticked for the map
        assert await group_box(both).get_attribute("aria-checked") == "true"
        assert await group_box(sld_only).is_disabled()
        assert await sld_only.locator(".feeder .box").first.is_disabled()

        # Unticking one feeder leaves its ancestors partly ticked (dash), ticking it again completes them
        first = both.locator(".feeder .box").first
        await first.click()
        await page.wait_for_function(
            "document.querySelector('app-layers-panel .group .box')?.getAttribute('aria-checked') === 'mixed'"
        )
        await first.click()
        await page.wait_for_function(
            "document.querySelector('app-layers-panel .group .box')?.getAttribute('aria-checked') === 'true'"
        )

        # An SLD-only feeder opened from the map view opens on the SLD
        await sld_only.locator(".feeder button.open", has_text=names[0]).click()
        await page.locator(".segmented button.on", has_text="Schematic").wait_for()
        assert not await group_box(sld_only).is_disabled()
        assert await group_box(sld_only).get_attribute("aria-checked") == "mixed"

        # Ticking the other one draws both diagrams side by side: the active one in the editor, the other in a
        # read-only viewer pane
        await sld_only.locator(".feeder", has_text=names[1]).locator(".box").click()
        # one feeder open in the editor; the others behind a single "SLDs" chip whose strip shows a small preview
        # of each ticked SLD feeder, one after another
        await page.locator("[data-testid=sld-feeder-chips]").wait_for(timeout=20000)
        assert "2" in await page.locator("[data-testid=sld-feeder-chips] b").inner_text()
        await page.locator("[data-testid=sld-feeder-chips]").click()
        chips = page.locator("[data-testid=sld-strip] .feeder-chip")
        await chips.nth(1).wait_for(timeout=20000)
        await page.locator("[data-testid=sld-strip] .thumb svg").nth(1).wait_for(timeout=20000)
        assert (
            await page.locator("[data-testid=sld-strip] sld-viewer").count() == 0
        )  # stand-in pictures, no rendering
        assert await group_box(sld_only).get_attribute("aria-checked") == "true"
        assert await chips.count() == 2
        first_code = await page.locator("app-sld-view .sld-host").get_attribute("data-feeder")
        second = await page.locator("[data-testid=sld-strip] .feeder-chip:not(.on)").get_attribute(
            "data-feeder"
        )
        assert first_code and second and first_code != second

        # Clicking a chip opens that feeder in the editor
        await page.locator(f".feeder-chip[data-feeder='{second}'] .open").click()
        await page.locator(".status .feeder", has_text=second).wait_for()
        await page.locator(f"app-sld-view .sld-host[data-feeder='{second}']").wait_for()
        await page.locator(f".feeder-chip.on[data-feeder='{second}']").wait_for()

        # Closing a preview unticks that feeder for the SLD (one left: no "SLDs" chip)
        await page.locator(f".feeder-chip[data-feeder='{first_code}'] .close").click()
        await page.locator("[data-testid=sld-feeder-chips]").wait_for(state="detached")
        assert await group_box(sld_only).get_attribute("aria-checked") == "mixed"

        # Back on the map, the SLD-only active feeder is not drawn there (the map has its own selection)
        await page.locator(".segmented button", has_text="Map").click()
        await page.locator(".status .feeder").wait_for(state="detached")

        # The chat collapses to the right for a full-screen map and comes back from the edge tab
        before = await page.evaluate("document.querySelector('.map-col').getBoundingClientRect().width")
        await page.locator("app-thread-header button[aria-label='Hide the assistant']").click()
        await page.locator(".chat-tab").wait_for()
        assert await page.locator(".chat-tab .badge").count() == 0  # nothing running, nothing unread
        full = await page.evaluate("document.querySelector('.map-col').getBoundingClientRect().width")
        assert full > before
        await page.locator(".chat-tab").click()
        await page.locator(".chat-tab").wait_for(state="detached")
        assert (
            await page.evaluate("document.querySelector('.map-col').getBoundingClientRect().width") == before
        )
        assert not errors, errors
        await browser.close()


PHOTO = {
    "name": "site.png",
    "mimeType": "image/png",
    # 1x1 transparent PNG
    "buffer": bytes.fromhex(
        "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
    ),
}


async def test_an_earlier_study_offers_a_rerun_and_leaves_the_current_result(
    test_settings: Settings, seeded_store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """docs/audit-and-fix-plan.md D2. With GRIDWRIGHT_E2E_STUDY_URL a running Study service solves; otherwise the
    stand-in of the unit tests answers."""
    study_url = os.environ.get("GRIDWRIGHT_E2E_STUDY_URL")
    if not study_url:
        FakeStudy().install(monkeypatch)
    settings = test_settings.model_copy(update={"study_url": study_url or "http://study.test"})
    code = next(f.code for f in (await seeded_store.hierarchy()).feeders)
    shots = os.environ.get("GRIDWRIGHT_E2E_SHOTS")  # folder for screenshots

    with serving(settings, seeded_store) as base:
        async with playwright.async_playwright() as p:
            browser = await _chrome(p)
            page = await browser.new_page(viewport={"width": 1366, "height": 633})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            await page.goto(base, wait_until="domcontentloaded")
            legend, earlier = page.get_by_test_id("study-legend"), page.get_by_test_id("study-earlier")
            findings = page.locator("app-findings-panel section")
            expect = playwright.expect

            async def say(text: str) -> None:
                await page.locator("app-composer textarea").fill(text)
                await page.locator("app-composer textarea").press("Enter")

            async def shown(other_than: str = "") -> str:
                """The id of the study on the map, once it is another one."""
                await legend.wait_for(timeout=60_000)
                await expect(legend).not_to_have_attribute("data-study", other_than, timeout=60_000)
                return str(await legend.get_attribute("data-study"))

            async def picture(name: str) -> None:
                if shots:
                    await page.wait_for_timeout(700)
                    await page.screenshot(path=Path(shots) / f"{name}.png")

            await say(f"run an OpenDSS power flow study on feeder {code}")
            first = await shown()
            await expect(earlier).to_have_count(0)
            await picture("1-current")

            # edited in another window: this one learns of it when the study is opened again
            node = {"op": "add_node", "node": {"id": "E2E-NEW", "lonlat": [77.2, 28.7]}}
            r = await page.request.post(
                f"{base}/api/v1/feeders/{code}/commands", data={"commands": [node], "summary": "node"}
            )
            assert r.ok, await r.text()
            await say(f"Show the voltage overlay of study {first}")
            await expect(earlier).to_contain_text(
                "The network was changed after this study ran", timeout=60_000
            )
            await expect(page.get_by_test_id("study-back")).to_have_count(0)
            await picture("2-earlier-alone")

            await say(f"run an OpenDSS power flow study on feeder {code}")
            second = await shown(first)
            await expect(earlier).to_have_count(0)
            before = await findings.all_inner_texts()

            await say(f"Show the loading overlay of study {first}")
            await expect(earlier).to_be_visible(timeout=60_000)
            await expect(legend).to_have_attribute("data-study", first)
            assert await findings.all_inner_texts() == before
            await picture("3-earlier-over-current")
            await page.get_by_test_id("study-back").click()
            await expect(legend).to_have_attribute("data-study", second)
            await expect(earlier).to_have_count(0)

            await page.get_by_test_id("study-runs").locator("summary").click()
            await expect(page.get_by_test_id(f"study-run-{second}")).to_contain_text("network as it is now")
            await page.get_by_test_id(f"study-run-{first}").scroll_into_view_if_needed()
            await picture("4-runs")
            await page.get_by_test_id(f"study-run-{first}").click()
            await expect(legend).to_have_attribute("data-study", first)
            await page.get_by_test_id("study-rerun").click()
            third = await shown(first)
            assert third not in (first, second)
            await expect(earlier).to_have_count(0)
            await page.get_by_test_id("study-about").locator("summary").click()
            await expect(page.get_by_test_id("study-about")).to_contain_text(first)  # what it repeats
            await page.get_by_test_id("study-about").locator("dl").scroll_into_view_if_needed()
            await picture("5-rerun")

            runs = await (await page.request.get(f"{base}/api/v1/studies", params={"feeder": code})).json()
            # newest first; a running service may also hold runs from before this test
            assert [(r["study_id"], r["network_state"]) for r in runs[:3]] == [
                (third, "current"),
                (second, "current"),
                (first, "changed"),
            ]
            assert not errors, errors
            await browser.close()
