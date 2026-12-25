"""The exact readers: a vector drawing read stroke by stroke (vector.py), the scene every exact reader produces
(scene.py), a clean raster render read by geometry (cad.py), and the comparison of a read document with the drawn
one (drawn.py)."""

from __future__ import annotations

import copy

import cv2
import numpy as np
import pytest

from gridwright_vision import cad
from gridwright_vision.drawn import compare_documents
from gridwright_vision.evaluate import compare, graph
from gridwright_vision.exact import read_vector
from gridwright_vision.scene import Bar, Label, Placed, Scene, network_of, split_label, to_document
from gridwright_vision.sld import MAPPED, pins, symbols, transform, validate_sld
from gridwright_vision.validate import validate
from gridwright_vision.vector import Prim, _path_points, is_svg, match_symbol, match_symbols, read_groups

LABELS = '<g fill="black" font-size="7" stroke="#FFFFFF" stroke-width="2">{}</g>'


def group(kind: str, x: float, y: float, rot: int = 0, mirror: bool = False, scale: float = 1.0, ident: str = "") -> str:
    parts = [f"translate({x} {y})"]
    if rot:
        parts.append(f"rotate({rot})")
    if mirror or scale != 1.0:
        parts.append(f"scale({-scale if mirror else scale} {scale})")
    return f'<g id="{ident}" transform="{" ".join(parts)}">{symbols()[kind]["svg"]}</g>'


def svg(body: str) -> bytes:
    return (f'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" viewBox="-100 -100 600 900">'
            f'<title>T</title><rect x="-100" y="-100" width="600" height="900" fill="#FFFFFF"/>{body}</svg>').encode()  # fmt: skip


def wires(*paths: str) -> str:
    return '<g fill="none" stroke="black" stroke-width="1">' + "".join(f'<polyline points="{p}"/>' for p in paths) + "</g>"


def texts(*lines: tuple[float, float, str]) -> str:
    return LABELS.format("".join(f'<text x="{x}" y="{y}" text-anchor="start">{t}</text>' for x, y, t in lines))


FEEDER = svg(
    wires("100,20 100,60", "100,100 100,160", "40,160 40,200", "160,160 160,200", "40,260 40,300", "40,440 40,480", "160,260 160,320")
    + '<line x1="0" y1="160" x2="200" y2="160" stroke="black" stroke-width="3"/>'
    + group("grid-source", 100, 0, ident="src")
    + group("breaker", 100, 80, ident="a")
    + group("fuse", 40, 230, ident="b")
    + group("transformer-2w", 70, 440, ident="c")
    + group("load", 40, 500, ident="d")
    + group("load-switch", 160, 240, ident="e")
    + texts((118, -2, "GRID"), (106, 78, "CB-1"), (106, 87, "1250A"), (106, 96, "25kA"), (46, 228, "FU-7"), (46, 237, "10A"),
            (74, 372, "DT-9"), (74, 381, "0.4MVA"), (74, 390, "11/0.433"), (46, 500, "LD-9"), (46, 509, "0.3MW"),
            (166, 232, "SW-3"), (166, 241, "N/O"))  # fmt: skip
)


# ---------------------------------------------------------------- vector: catalogue matching
@pytest.mark.parametrize("kind", sorted(symbols()))
def test_every_catalogue_symbol_is_recognised_in_every_turn_and_scale(kind: str) -> None:
    """Each symbol, turned, mirrored and scaled, is matched to a symbol that draws exactly the same strokes, with
    its pins on the same points."""
    for rot in (0, 90, 180, 270):
        for mirror in (False, True):
            scale = 1.5 if rot == 90 else 1.0
            groups, _, _ = read_groups(svg(group(kind, 200, 300, rot, mirror, scale, "x")))
            found = match_symbols(groups[0].prims)
            assert found, (kind, rot, mirror)
            want = {(round(x, 3), round(y, 3)) for x, y in
                    (transform(p, {"at": (200, 300), "rot": rot, "mirror": mirror, "scale": scale}) for p in pins(kind).values())}
            # a symmetric picture fits in several turns (the wires then say which): the true pins are among them
            same_kind = [p for p in found if p.kind == kind]
            assert same_kind, (kind, [p.kind for p in found])
            assert any({(round(x, 0), round(y, 0)) for x, y in p.pin_points().values()} == {(round(x, 0), round(y, 0)) for x, y in want}
                       for p in same_kind), (kind, rot, mirror)
            assert found[0].scale == pytest.approx(scale, rel=1e-3)


def test_strokes_that_are_no_symbol_are_not_matched() -> None:
    assert match_symbol([Prim("line", [(0, 0), (10, 0)]), Prim("line", [(0, 5), (10, 5)]), Prim("line", [(3, 0), (3, 9)])]) is None


def test_svg_detection_and_path_points() -> None:
    assert is_svg(b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>')
    assert not is_svg(b"\x89PNG\r\n")
    assert _path_points("M0 0 L10 0 l0 5 H2 v-3 Z") == [(0, 0), (10, 0), (10, 5), (2, 5), (2, 2)]


# ---------------------------------------------------------------- vector: a whole drawing
def test_a_vector_drawing_is_read_exactly() -> None:
    network, doc, report = read_vector(FEEDER, code="T1")
    assert report["mode"] == "vector" and not report["schema_errors"] and not report["sld_errors"]
    assert validate(network) == [] and validate_sld(doc, network) == []
    by_name = {e.get("name"): e for e in doc["elements"]}
    assert {e["kind"] for e in doc["elements"]} == {"grid-source", "breaker", "fuse", "transformer-2w", "load", "load-switch"}
    assert by_name["CB-1"]["params"] == {"In": 1250, "Icu": 25}
    assert by_name["DT-9"]["params"] == {"S": 0.4, "ratio": "11/0.433"}
    assert by_name["LD-9"]["params"] == {"P": 0.3}
    assert by_name["SW-3"]["state"] == {"open": True} and by_name["CB-1"]["state"] == {"open": False}
    assert by_name["FU-7"]["state"] == {"blown": False} and by_name["FU-7"]["params"] == {"In": 10}
    assert len(doc["buses"]) == 1 and doc["buses"][0]["layout"] == {"at": [100.0, 160.0], "span": 200.0}
    assert doc["layout"][by_name["DT-9"]["id"]] == {"at": [70.0, 440.0]}
    # the network: source - breaker - bus; fuse - transformer - load on one tap, an open switch on the other
    kinds = sorted(graph(network)[0].values())
    assert kinds == ["breaker", "fuse", "source", "spot_load", "switch:open", "transformer"]
    by_label = {d["label"]: d for d in network["devices"]}
    assert by_label["SW-3"]["state"] == "open" and by_label["DT-9"]["attributes"]["kva"] == 400.0
    sections = {s["id"]: s for s in network["sections"]}
    assert sections[by_label["FU-7"]["section_id"]]["to_node"] == sections[by_label["DT-9"]["section_id"]]["from_node"]
    assert sections[by_label["DT-9"]["section_id"]]["to_node"] == sections[by_label["LD-9"]["section_id"]]["from_node"]


def test_ids_in_the_file_decide_nothing() -> None:
    renamed = FEEDER.replace(b'id="a"', b'id="zzz"').replace(b'id="c"', b"")
    a, b = read_vector(FEEDER, code="T")[1], read_vector(renamed, code="T")[1]
    assert compare_documents(b, a)["exact_with_state"]


def test_a_wire_touching_another_joins_it_only_at_a_dot() -> None:
    """The editor draws a dot wherever three wires meet, so a wire end on the middle of another wire is no joint."""
    body = (wires("0,0 0,100", "0,50 60,50") + group("load", 0, 120, ident="l") + group("load", 60, 70, ident="m")
            + group("grid-source", 0, -20, ident="s"))  # fmt: skip
    plain = read_vector(svg(body), code="T")[0]
    dotted = read_vector(svg(body + '<circle cx="0" cy="50" r="3.5" fill="black"/>'), code="T")[0]

    def fed(network: dict) -> int:  # loads on the source's node
        _, nodes = graph(network)
        return max((sum(1 for e in m if e.startswith("spot_load")) for m in nodes.values() if "source" in m), default=0)

    assert fed(plain) == 1 and fed(dotted) == 2


# ---------------------------------------------------------------- scene
def test_label_lines_split_into_name_parameters_and_state() -> None:
    assert split_label("breaker", ["CB-1", "1250A", "25kA"]) == ("CB-1", {"In": 1250, "Icu": 25}, False)
    assert split_label("breaker", ["CB-1", "25kA", "N/O"]) == ("CB-1", {"Icu": 25}, True)
    assert split_label("load-switch", ["TIE 4", "N/O"]) == ("TIE 4", {}, True)
    assert split_label("fuse", ["FU-1", "10A", "BLOWN"]) == ("FU-1", {"In": 10}, True)
    assert split_label("transformer-2w", ["DT 250A"]) == ("DT 250A", {}, False)  # the only line is the name
    assert split_label("transformer-2w", ["DT-1", "0.25MVA", "11/0.433"]) == ("DT-1", {"S": 0.25, "ratio": "11/0.433"}, False)
    assert split_label("grid-source", ["11 kV source"]) == ("11 kV source", {}, False)


def test_scene_with_a_pin_to_pin_wire_gets_a_node_between() -> None:
    scene = Scene(
        symbols=[Placed("grid-source", (0, 0), box=(-16, -31, 16, 22)), Placed("load", (0, 80), box=(-8, 58, 8, 104))],
        wires=[[(0, 20), (0, 60)]],
        labels=[Label((20, 0), ["SRC"])],
    )
    doc = to_document(scene, code="P")
    network, _, _ = network_of(doc, code="P")
    assert validate(network) == [] and validate_sld(doc, network) == []
    assert len(doc["junctions"]) == 1 and len(doc["wires"]) == 2
    assert graph(network)[1] and compare(network, network)["isomorphic"]


def test_a_busbar_collects_every_wire_that_ends_on_it() -> None:
    scene = Scene(
        symbols=[Placed("load", (x, 60), box=(x - 8, 38, x + 8, 84)) for x in (0, 40, 80)],
        bars=[Bar((-20, 0), (100, 0))],
        wires=[[(x, 0), (x, 40)] for x in (0, 40, 80)],
    )
    doc = to_document(scene, code="B")
    network, _, _ = network_of(doc, code="B")
    assert len(doc["buses"]) == 1 and all(w["ends"][0] == doc["buses"][0]["id"] for w in doc["wires"])
    assert len({s["from_node"] for s in network["sections"]}) == 1  # the three loads hang on one node


# ---------------------------------------------------------------- drawn: comparison
def test_compare_documents_sees_names_parameters_states_and_pins() -> None:
    gold = read_vector(FEEDER, code="T")[1]
    same = compare_documents(copy.deepcopy(gold), gold)
    assert same["exact"] and same["exact_with_state"] and same["wiring"]["f1"] == 1.0

    renamed = copy.deepcopy(gold)
    next(e for e in renamed["elements"] if e.get("name") == "CB-1")["name"] = "CB-I"
    r = compare_documents(renamed, gold)
    assert r["topology_exact"] and not r["exact"] and r["names"]["f1"] < 1 and r["kinds"]["f1"] == 1.0

    closed = copy.deepcopy(gold)
    next(e for e in closed["elements"] if e.get("name") == "SW-3")["state"] = {"open": False}
    r = compare_documents(closed, gold)
    assert r["exact"] and not r["exact_with_state"]

    turned = copy.deepcopy(gold)  # the transformer wired the other way round
    tid = next(e["id"] for e in turned["elements"] if e["kind"] == "transformer-2w")
    for w in turned["wires"]:
        w["ends"] = [{f"{tid}.t1": f"{tid}.t2", f"{tid}.t2": f"{tid}.t1"}.get(end, end) for end in w["ends"]]
    assert not compare_documents(turned, gold)["topology_exact"]


def test_an_unnamed_symbol_is_drawn_with_its_id() -> None:
    gold = read_vector(FEEDER, code="T")[1]
    stored = copy.deepcopy(gold)
    e = next(e for e in stored["elements"] if e.get("name") == "FU-7")
    old = e["id"]
    e.pop("name")
    e["id"] = "FU-7"
    stored["layout"]["FU-7"] = stored["layout"].pop(old)
    for w in stored["wires"]:
        w["ends"] = [end.replace(f"{old}.", "FU-7.") for end in w["ends"]]
    assert compare_documents(gold, stored)["exact"]  # the drawing shows "FU-7" either way


# ---------------------------------------------------------------- cad: a clean raster render
def render(scale: float = 2.0) -> np.ndarray:
    """The FEEDER drawing rasterised with the catalogue's own strokes (no writing)."""
    w, h = int(700 * scale), int(1000 * scale)
    img = np.full((h, w), 255, np.uint8)
    ox, oy = 150, 150

    def px(p: tuple[float, float]) -> tuple[int, int]:
        return (int(round(((p[0] + ox) * scale - 0.5) * 16)), int(round(((p[1] + oy) * scale - 0.5) * 16)))

    th = max(1, round(scale))
    for a, b in (((100, 20), (100, 60)), ((100, 100), (100, 160)), ((40, 160), (40, 200)), ((160, 160), (160, 200)),
                 ((40, 260), (40, 300)), ((40, 440), (40, 480)), ((160, 260), (160, 320))):  # fmt: skip
        cv2.line(img, px(a), px(b), 0, th, cv2.LINE_8, 4)
    cv2.line(img, px((0, 160)), px((200, 160)), 0, round(3 * scale), cv2.LINE_8, 4)
    for kind, at in (("grid-source", (100, 0)), ("breaker", (100, 80)), ("fuse", (40, 230)), ("transformer-2w", (70, 440)),
                     ("load", (40, 500)), ("load-switch", (160, 240))):  # fmt: skip
        for pts, closed, filled in cad._strokes(kind):
            arr = np.array([px((x + at[0], y + at[1])) for x, y in pts], np.int32)
            if filled:
                cv2.fillPoly(img, [arr], 0, cv2.LINE_8, 4)
            cv2.polylines(img, [arr], closed, 0, th, cv2.LINE_8, 4)
    return img


def test_a_clean_render_is_read_by_geometry() -> None:
    scene, facts = cad.read_cad(render(2.0), ocr=None)
    assert facts["usable"] and facts["scale"] == pytest.approx(2.0, rel=0.005)
    assert sorted(s.kind for s in scene.symbols) == ["breaker", "fuse", "grid-source", "load", "load-switch", "transformer-2w"]
    assert len(scene.bars) == 1 and not scene.dots
    doc = to_document(scene, code="R")
    network, _, _ = network_of(doc, code="R")
    assert validate(network) == [] and validate_sld(doc, network) == []
    gold = read_vector(FEEDER, code="R")[1]
    r = compare_documents(doc, gold)
    assert r["topology_exact"], r  # the same symbols on the same pins and wires (the render has no writing)


def test_a_photo_is_not_taken_for_a_render() -> None:
    rng = np.random.default_rng(1)
    photo = np.clip(rng.normal(150, 40, (400, 400)), 0, 255).astype(np.uint8)
    scene, facts = cad.read_cad(photo, ocr=None)
    assert not facts["usable"] and not scene.symbols


def test_templates_drop_turns_that_look_the_same() -> None:
    assert len(cad.templates(["fuse"], 2.0)) == 2  # upright and lying down
    assert len(cad.templates(["transformer-2w"], 2.0)) <= 4
    assert all(t.ink > 0 and t.band_px > 0 for t in cad.templates(sorted(MAPPED), 2.0, turns=False))


def test_the_api_reads_an_svg_without_a_model() -> None:
    from fastapi.testclient import TestClient

    from gridwright_vision.api import app

    r = TestClient(app).post("/convert", files={"file": ("feeder.svg", FEEDER, "image/svg+xml")}, data={"feeder_code": "API1"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["report"]["mode"] == "vector" and body["network"]["feeder_code"] == "API1"
    assert len(body["sld"]["elements"]) == 6 and not body["report"]["schema_errors"]


def sheet(kinds: list[str], rot: int, scale: float = 2.0) -> tuple[np.ndarray, list[tuple[str, tuple[float, float]]]]:
    """Every kind once in a row, turned by ``rot``, each on a wire from its first pin (drawn with the catalogue's
    own strokes)."""
    step, n = 200, len(kinds)
    img = np.full((int(520 * scale), int((n * step + 200) * scale)), 255, np.uint8)
    th = max(1, round(scale))

    def px(p: tuple[float, float]) -> tuple[int, int]:
        return (int(round((p[0] * scale - 0.5) * 16)), int(round((p[1] * scale - 0.5) * 16)))

    placed = []
    for i, kind in enumerate(kinds):
        at = (200.0 + i * step, 260.0)
        place = {"at": at, "rot": rot, "mirror": False, "scale": 1.0}
        for pts, closed, filled in cad._strokes(kind):
            arr = np.array([px(transform(q, place)) for q in pts], np.int32)
            if filled:
                cv2.fillPoly(img, [arr], 0, cv2.LINE_8, 4)
            cv2.polylines(img, [arr], closed, 0, th, cv2.LINE_8, 4)
        pin = transform(next(iter(pins(kind).values())), place)
        away = (pin[0] - at[0], pin[1] - at[1])
        far = (pin[0] + (60 if away[0] > 1 else -60 if away[0] < -1 else 0), pin[1] + (60 if away[1] > 1 else -60 if away[1] < -1 else 0))
        if far == pin:
            far = (pin[0], pin[1] - 60)
        cv2.line(img, px(pin), px(far), 0, th, cv2.LINE_8, 4)
        placed.append((kind, at))
    return img, placed


@pytest.mark.parametrize("rot", [0, 90, 180, 270])
def test_network_device_symbols_are_told_apart_in_a_render(rot: int) -> None:
    """A disconnector is a load switch without its ring, a fuse a fuse-switch without its blade: each is read as
    itself, upright and turned. (Symbols with letters or curves in them are left out: the template has neither.)"""
    kinds = ["breaker", "load-switch", "disconnector", "fuse", "transformer-2w", "load", "shunt-capacitor", "voltage-regulator"]
    img, placed = sheet(kinds, rot)
    scene, facts = cad.read_cad(img, ocr=None, scale=2.0, force=True)
    assert len(scene.symbols) == len(placed), ([s.kind for s in scene.symbols], facts)
    for kind, at in placed:  # by where the picture is (a symmetric symbol may come back in an equivalent turn)
        near = [s.kind for s in scene.symbols if abs((s.box[0] + s.box[2]) / 2 - at[0]) < 90]
        assert near == [kind], (kind, rot, near)


def png_with(doc: dict | None) -> bytes:
    """A 1x1 PNG, carrying ``doc`` the way the SLD editor's export does (iTXt ``gridplan.sld``, zlib)."""
    import json
    import struct
    import zlib

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
    out += chunk(b"IDAT", zlib.compress(b"\x00\xff"))
    if doc is not None:
        out += chunk(b"iTXt", b"gridplan.sld\x00\x01\x00\x00\x00" + zlib.compress(json.dumps(doc).encode()))
    return out + chunk(b"IEND", b"")


def test_a_png_exported_by_the_editor_gives_back_its_diagram() -> None:
    from gridwright_vision.exact import embedded_diagram, read_embedded

    drawn = read_vector(FEEDER, code="T")[1]
    for e in drawn["elements"]:
        e.pop("ref", None)
        e["equipment"] = {"type": "x", "id": "LIB-1"}  # chosen in the platform, not on the drawing
    data = png_with(drawn)
    assert embedded_diagram(data)["elements"] == drawn["elements"]
    network, doc, report = read_embedded(data, code="EMB")
    assert report["mode"] == "embedded" and not report["schema_errors"] and not report["sld_errors"]
    assert compare_documents(doc, drawn)["exact_with_state"]
    assert all("equipment" not in e for e in doc["elements"]) and doc["meta"]["gridplan"]["feeder_code"] == "EMB"
    assert sorted(graph(network)[0].values()) == ["breaker", "fuse", "source", "spot_load", "switch:open", "transformer"]
    assert read_embedded(png_with(None)) is None and embedded_diagram(b"not a png") is None


def test_the_api_exact_reader_declines_what_is_no_platform_drawing() -> None:
    from fastapi.testclient import TestClient

    from gridwright_vision.api import app

    client = TestClient(app)
    ok = client.post("/convert", files={"file": ("x.png", png_with(read_vector(FEEDER, code="T")[1]), "image/png")},
                     data={"reader": "exact", "feeder_code": "E1"})  # fmt: skip
    assert ok.status_code == 200 and ok.json()["report"]["mode"] == "embedded"
    rng = np.random.default_rng(3)
    _, photo = cv2.imencode(".png", np.clip(rng.normal(150, 40, (300, 300)), 0, 255).astype(np.uint8))
    no = client.post("/convert", files={"file": ("p.png", photo.tobytes(), "image/png")}, data={"reader": "exact"})
    assert no.status_code == 422 and no.json()["detail"]["code"] == "not_exact"
