"""Exact import of drawings the platform made, through the gridwright-vision service (gridwright/sketch/vision.py).

The service is replaced by a mock transport that answers with a real gridwright-vision reply (a PNG export of the SLD
editor, read by ``exact.read_embedded``), with the feeder code the backend asked for.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from gridwright.core.errors import DependencyUnavailableError, ValidationFailedError
from gridwright.services.container import Services
from gridwright.sketch import vision
from gridwright.sketch.service import SketchService
from gridwright.sketch.store import FileSketchStore
from gridwright.sketch.vision import NotExactDrawingError, read_exact

REPLY = (Path(__file__).parent.parent / "fixtures" / "gridwright_vision_exact_response.json").read_text(
    encoding="utf-8"
)


def mock(status: int = 200, detail: Any = None) -> tuple[httpx.MockTransport, list[dict[str, str]]]:
    seen: list[dict[str, str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("latin-1")
        form = {}
        for part in body.split("--")[1:]:
            if 'name="' in part and "filename=" not in part:
                name = part.split('name="', 1)[1].split('"', 1)[0]
                form[name] = part.split("\r\n\r\n", 1)[1].rsplit("\r\n", 1)[0]
        seen.append(form)
        if status != 200:
            return httpx.Response(status, json={"detail": detail})
        return httpx.Response(
            200,
            text=REPLY.replace("@CODE@", form["feeder_code"]),
            headers={"content-type": "application/json"},
        )

    return httpx.MockTransport(handle), seen


@pytest.fixture
def service(services: Services, monkeypatch: pytest.MonkeyPatch) -> SketchService:
    services.settings.vision_url = "http://gridwright_vision.test"
    return SketchService(services, FileSketchStore(None))


def use(monkeypatch: pytest.MonkeyPatch, transport: httpx.MockTransport) -> None:
    async def patched(*args: Any, **kw: Any) -> dict[str, Any]:
        return await read_exact(*args, transport=transport, **kw)

    monkeypatch.setattr(vision, "read_exact", patched)


async def test_a_platform_drawing_becomes_a_feeder_at_once(service: SketchService, services: Services,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    transport, seen = mock()
    use(monkeypatch, transport)
    out = await service.import_exact(
        b"\x89PNG\r\n\x1a\n...", "image/png", "HLTP.png", feeder_name="Birchwood"
    )
    assert seen and seen[0]["reader"] == "exact" and seen[0]["feeder_code"] == out.feeder_code
    assert out.mode == "embedded" and out.devices == 6 and out.symbols == 7
    assert out.feeder_name == "BIRCHWOOD" and out.substation_code == "UNASSIGNED"
    net = await services.networks.get(out.feeder_code)
    assert net.feeder_code == out.feeder_code and len(net.devices) == 6
    assert {d.type.value for d in net.devices} == {"breaker", "switch", "transformer", "spot_load"}
    diagram = await services.store.get_diagram(out.feeder_code)
    assert diagram is not None and diagram.feeder_code == out.feeder_code and diagram.source.value == "vision"
    assert {e.kind for e in diagram.elements} == {
        "grid-source",
        "breaker",
        "load-switch",
        "transformer-2w",
        "load",
    }
    refs = {e.ref for e in diagram.elements if e.ref}
    assert all(r.split(":", 1)[1] in {d.id for d in net.devices} or r.startswith("source:") for r in refs)
    feeder = await services.networks.feeder(out.feeder_code)
    assert feeder.mode.value == "schematic" and feeder.status.value == "draft"
    history = await services.store.history(out.feeder_code)
    assert any(r.commands and r.commands[0]["op"] == "import_sld_drawing" for r in history)


async def test_a_hand_drawing_is_declined_for_the_sketch_import(
    service: SketchService, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport, _ = mock(
        422, {"code": "not_exact", "message": "not a drawing of the platform's symbol catalogue"}
    )
    use(monkeypatch, transport)
    with pytest.raises(NotExactDrawingError):
        await service.import_exact(b"\x89PNG...", "image/png", "pencil.png")


async def test_other_service_failures(
    service: SketchService, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport, _ = mock(422, "could not read the drawing: broken file")
    use(monkeypatch, transport)
    with pytest.raises(ValidationFailedError):
        await service.import_exact(b"x", "image/png", "broken.png")
    transport, _ = mock(500, "boom")
    use(monkeypatch, transport)
    with pytest.raises(DependencyUnavailableError):
        await service.import_exact(b"x", "image/png", "x.png")
    services.settings.vision_url = None
    with pytest.raises(DependencyUnavailableError, match="not configured"):
        await service.import_exact(b"x", "image/png", "x.png")


async def test_unreachable_service() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    from gridwright.config import Settings

    settings = Settings(vision_url="http://127.0.0.1:1", database_url=None)
    with pytest.raises(DependencyUnavailableError, match="not reachable"):
        await read_exact(settings, b"x", "x.png", "image/png", feeder_code="F", default_kv=11.0,
                         transport=httpx.MockTransport(refuse))  # fmt: skip
    assert json.loads(REPLY)["report"]["mode"] == "embedded"


def test_auto_layout_drops_the_imported_drawings_own_wiring() -> None:
    """A drawing read by gridwright-vision has extra, unlinked joints and bars (only one anchor per node carries the
    node). Laying it out afresh must not leave them behind where the network used to be."""
    from gridwright.domain.network import FeederNetwork
    from gridwright.sld.document import DiagramFile
    from gridwright.sld.layout import auto_layout
    from gridwright.sld.render import rebuild, relayout

    body = json.loads(REPLY.replace("@CODE@", "FDR-T"))
    net = FeederNetwork.model_validate(body["network"])
    stored = DiagramFile.model_validate(body["sld"])
    assert any(j.ref is None for j in stored.junctions) and any(b.ref is None for b in stored.buses)
    out = relayout(net, stored)
    assert all(i.ref for i in out.node_items()), [i.id for i in out.node_items() if not i.ref]
    ends = {end.split(".", 1)[0] for w in out.wires for end in w.ends}
    assert ends <= {e.id for e in out.elements} | {i.id for i in out.node_items()}
    # keeping positions (a re-render after a network change) still keeps the drawing as it is
    kept = rebuild(net, auto_layout(net), stored, keep=True)
    assert sum(1 for j in kept.junctions if j.ref is None) == sum(
        1 for j in stored.junctions if j.ref is None
    )
