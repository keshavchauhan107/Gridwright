"""The SLD document laid over the drawing (sld.py): the SLD editor's DiagramFile with the platform's extension
fields (docs/sld-document.md), its vendored schema and symbol catalogue, and two batch-run regressions."""

from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from gridwright_vision import sld as S
from gridwright_vision.config import Settings
from gridwright_vision.diagram import Diagram
from gridwright_vision.evaluate import check_sld, compare, sld_graph, summarise_sld
from gridwright_vision.ink import _components
from gridwright_vision.local.reader import LocalReader
from gridwright_vision.pipeline import convert
from gridwright_vision.synth import make_sld, oracle
from gridwright_vision.vlm.client import ScriptedClient

DOCS = Path(__file__).resolve().parents[2] / "docs" / "nahb-schema"
VENDORED = Path(S.__file__).parent / "schema"


def _convert(seed: int, bays: int, hand: bool = False, extras: bool = False):
    img, gold = make_sld(seed, bays, hand=hand, extras=extras)
    settings = Settings(models=["m1"], votes=1, verify_rounds=0, cache_dir=None)
    png = cv2.imencode(".png", img)[1].tobytes()
    r = convert(png, settings=settings, client=ScriptedClient(oracle(gold)), feeder_code="T", underlay_href="t.underlay.jpg")
    return r, gold


# ---------------------------------------------------------------- vendored copies
def test_vendored_sld_schema_matches_platform():
    if not (DOCS / "sld.schema.json").is_file():
        pytest.skip("not inside the Gridwright repository")
    assert S.schema() == json.loads((DOCS / "sld.schema.json").read_text(encoding="utf-8"))


def test_vendored_symbol_catalogue_matches_platform():
    if not (DOCS / "sld-symbols.json").is_file():
        pytest.skip("not inside the Gridwright repository")
    vendored = json.loads((VENDORED / "sld-symbols.json").read_text(encoding="utf-8"))
    assert vendored == json.loads((DOCS / "sld-symbols.json").read_text(encoding="utf-8"))


def test_catalogue_has_every_kind_this_project_writes():
    kinds = set(S._KIND.values()) | set(S._DRAWING.values()) | {k for _, k in S._METERS} | {"disconnector", "generator", "grid-source"}
    assert kinds <= set(S.symbols())
    for kind in S.MAPPED:
        assert kind in S.symbols()
    for kind in ("breaker", "load-switch", "disconnector", "fuse", "recloser", "sectionalizer", "voltage-regulator",
                 "transformer-2w", "ct"):  # fmt: skip
        assert S.is_series(kind) and set(S.SERIES_PINS) <= set(S.pins(kind))
    for kind, pin in S._ONE_PIN.items():
        assert pin in S.pins(kind) and not S.is_series(kind)
    assert S.pins("transformer-2w") == {"t1": (-30.0, -140.0), "t2": (-30.0, 0.0)}  # pins are not about the hotspot


# ---------------------------------------------------------------- geometry
def test_transform_is_the_editors():
    p = {"at": [100.0, 200.0], "rot": 0, "mirror": False, "scale": 1.0}
    assert S.transform((-30, -140), p) == (70.0, 60.0)
    assert S.transform((-30, -140), {**p, "rot": 90}) == (240.0, 170.0)  # clockwise on screen (y down)
    assert S.transform((-30, -140), {**p, "rot": 180}) == (130.0, 340.0)
    assert S.transform((-30, -140), {**p, "rot": 270}) == (-40.0, 230.0)
    assert S.transform((-30, -140), {**p, "mirror": True}) == (130.0, 60.0)  # mirror flips x before the turn
    assert S.transform((-30, -140), {**p, "mirror": True, "rot": 90, "scale": 0.5}) == (170.0, 215.0)


@pytest.mark.parametrize("kind", ["transformer-2w", "load-switch", "breaker", "ct", "fuse"])
@pytest.mark.parametrize(("a", "b"), [((50, 20), (50, 90)), ((50, 90), (50, 20)), ((10, 40), (80, 40)), ((80, 40), (10, 40))])
def test_two_pin_symbol_lands_on_its_drawn_terminals(kind, a, b):
    p = S._place(kind, {"t1": a, "t2": b}, None)
    for pin, target in (("t1", a), ("t2", b)):
        assert math.dist(S.transform(S.pins(kind)[pin], p), target) < 0.05
    assert p["rot"] in (0, 90, 180, 270) and S.MIN_SCALE <= p["scale"] <= S.MAX_SCALE


def test_one_pin_symbol_hangs_on_its_terminal_and_turns_to_its_body():
    below = S._place("load", {"t_top": (50.0, 40.0)}, (40.0, 40.0, 60.0, 60.0))  # drawn below its terminal
    assert below["rot"] == 0 and S.transform(S.pins("load")["t_top"], below) == pytest.approx((50.0, 40.0), abs=0.01)
    right = S._place("load", {"t_top": (50.0, 40.0)}, (50.0, 30.0, 70.0, 50.0))  # drawn to the right of it
    assert right["rot"] == 270 and S.transform(S.pins("load")["t_top"], right) == pytest.approx((50.0, 40.0), abs=0.01)
    source = S._place("grid-source", {"t_bottom": (50.0, 40.0)}, (35.0, 10.0, 65.0, 40.0))  # body above its pin
    assert source["rot"] == 0


def test_orthogonal_paths():
    assert S._ortho([(0, 0), (0.4, 30), (0, 60)]) == [(0, 0), (0, 60)]  # pen wobble is not a bend
    assert S._ortho([(0, 0), (0, 30), (40, 30.5), (40, 60)]) == [(0, 0), (0, 30.25), (40, 30.25), (40, 60)]
    assert S._ortho([(0, 0), (0, 60), (50, 61)]) == [(0, 0), (0, 61), (50, 61)]  # the bend meets both ends
    assert S._ortho([(0, 0), (2, 60)]) == [(0, 0), (0, 30.0), (2, 30.0), (2, 60)]  # ends out of line: a jog
    assert S._ortho([(7, 0), (7.5, 40)], None, "x") == [(7, 0), (7, 40)]  # a tap slides along its bar
    for path in (S._ortho([(0, 0), (30, 31), (80, 30), (81, 90)]), S._ortho([(0, 0), (50, 50)])):
        assert all(a[0] == b[0] or a[1] == b[1] for a, b in zip(path, path[1:], strict=False))


def test_ids():
    taken: set[str] = set()
    assert S.make_id("breaker:T:CB1", taken) == "breaker_T_CB1"
    assert S.make_id("breaker:T:CB1", taken) == "breaker_T_CB1_2"
    assert S.make_id("j_T:M4.1.T0", taken) == "j_T_M4_1_T0"  # no dot: the editor splits pin references there
    assert S.wire_id("a.t1", "b") == S.wire_id("b", "a.t1") and re.fullmatch(r"w_[0-9a-z]+", S.wire_id("a.t1", "b"))
    assert S.wire_id("", "") == "w_" + _base36(0x811C9DC5 ^ ord("|"), 0x01000193)  # FNV-1a, as wireIdFromEnds


def _base36(h: int, prime: int) -> str:
    h = (h * prime) & 0xFFFFFFFF
    out = ""
    while True:
        h, r = divmod(h, 36)
        out = "0123456789abcdefghijklmnopqrstuvwxyz"[r] + out
        if not h:
            return out


# ---------------------------------------------------------------- the document of a converted drawing
@pytest.mark.parametrize(("seed", "bays", "hand"), [(0, 3, False), (2, 4, True), (7, 7, False), (5, 6, True)])
def test_document_lies_over_the_drawing(seed, bays, hand):
    r, _ = _convert(seed, bays, hand)
    doc, net = r.sld, r.network
    assert r.report["sld_errors"] == [] and S.validate_sld(doc, net) == []

    # the editor's DiagramFile with the platform block
    assert doc["version"] == "1" and set(doc) == {"version", "meta", "elements", "buses", "junctions", "wires", "layout"}
    gp = doc["meta"]["gridplan"]
    assert (gp["format"], gp["format_version"], gp["feeder_code"], gp["revision"], gp["source"]) == (
        "gridplan.sld", "2.0.0", "T", 0, "vision")  # fmt: skip
    w, h = r.prepared.size
    u = gp["underlay"]
    assert (u["kind"], u["href"], u["width"], u["height"], u["scale"], u["at"]) == ("image", "t.underlay.jpg", w, h, 0.5, [0.0, 0.0])
    assert doc["meta"]["title"]

    # ids are handles the editor can split pin references on; refs resolve into the network
    ids = [x["id"] for x in [*doc["elements"], *doc["buses"], *doc["junctions"]]]
    assert len(ids) == len(set(ids)) and all(re.fullmatch(r"[A-Za-z0-9_:-]+", i) for i in ids)
    devices = {f"{d['type']}:{d['id']}": d for d in net["devices"]}
    refs = {e["ref"] for e in doc["elements"]}
    assert refs == set(devices) | {f"source:{net['source']['id']}"}
    for e in doc["elements"]:
        assert e["equipment"] is None and e["kind"] in S.symbols()
        if e["ref"] in devices:
            assert e["kind"] == S.element_kind(devices[e["ref"]])
    nodes = {n["id"] for n in net["nodes"]}
    drawn = {a["ref"].removeprefix("node:") for a in [*doc["buses"], *doc["junctions"]]}
    assert drawn <= nodes and nodes - drawn == S._stub_nodes(net)  # a load's own node is its pin
    sections = {s["id"] for s in net["sections"]}
    assert {w["ref"].removeprefix("section:") for w in doc["wires"] if "ref" in w} == sections
    assert [w for w in doc["wires"] if "ref" not in w and not any(e.startswith("source_") for e in w["ends"])] == []

    # state and ratings read from the drawing
    by_ref = {e["ref"]: e for e in doc["elements"]}
    tie = next(d for d in net["devices"] if d["label"] == "NOP")
    assert by_ref[f"switch:{tie['id']}"]["state"] == {"open": True}
    for d in net["devices"]:
        e = by_ref[f"{d['type']}:{d['id']}"]
        if d["type"] == "transformer":
            assert e["params"]["S"] == d["attributes"]["kva"] / 1000 and e["kind"] == "transformer-2w"
        if d["type"] == "breaker":
            assert e["state"] == {"open": False}

    # pins lie on the drawn terminal points (hotspot placement), symbols are inside the sheet
    drawn_pins = S.drawn_pins(net, r.diagram)
    assert set(drawn_pins) == {e["id"] for e in doc["elements"]}
    o = S.overlay_error(doc, drawn_pins)
    assert o == r.report["sld_overlay"]
    assert o["pins"] >= len(doc["elements"]) and o["mean_px"] <= 2.0 and o["max_px"] <= 2 * S.ALIGN / S.SCALE
    for e in doc["elements"]:
        p = doc["layout"][e["id"]]
        assert p["rot"] in (0, 90, 180, 270) and S.MIN_SCALE <= p["scale"] <= S.MAX_SCALE
        assert 0 <= p["at"][0] <= w * 0.5 and 0 <= p["at"][1] <= h * 0.5

    # wires: the editor's id, orthogonal paths from end to end, bends where the ink bends
    for wire in doc["wires"]:
        assert wire["id"] == S.wire_id(*wire["ends"])
        path = wire["path"]
        assert all(a[0] == b[0] or a[1] == b[1] for a, b in zip(path, path[1:], strict=False)), wire
        for end, p in ((wire["ends"][0], path[0]), (wire["ends"][1], path[-1])):
            assert math.dist(S.end_point(doc, end, tuple(p)), p) <= 0.05
    assert any(len(w["path"]) > 2 for w in doc["wires"])  # the capacitor spur turns a corner
    bus = next(b for b in doc["buses"] if b["name"] == "11 kV BUS")
    assert bus["params"] == {"Un": 11.0} and bus["layout"]["rot"] == 0 and bus["layout"]["span"] > 500
    assert bus["layout"]["at"][0] == pytest.approx(400, abs=3)  # ``at`` is the middle of the bar

    # the document alone says what the network says
    c = check_sld(doc, net, r.diagram)
    assert c["valid"] and c["consistent"] and c["overlay"] == o


@pytest.mark.parametrize(("seed", "bays", "hand"), [(0, 3, False), (3, 5, True), (7, 7, False)])
def test_symbols_without_a_network_device_are_drawing_only_elements(seed, bays, hand):
    plain, gold = _convert(seed, bays, hand)
    r, _ = _convert(seed, bays, hand, extras=True)
    assert compare(r.network, plain.network)["isomorphic"] and compare(r.network, gold.network())["isomorphic"]
    assert len(r.network["devices"]) == len(plain.network["devices"])  # the network is as without them
    doc = r.sld
    extra = {e["kind"]: e for e in doc["elements"] if "ref" not in e}
    assert set(extra) == {"ct", "arrester"} and all("equipment" not in e for e in extra.values())
    assert r.report["summary"]["drawing_only"] == 2
    ends = [end for w in doc["wires"] for end in w["ends"]]
    ct = extra["ct"]["id"]
    assert f"{ct}.t1" in ends and f"{ct}.t2" in ends  # in series: the line goes through it
    assert f"{extra['arrester']['id']}.t1" in ends
    # the CT sits on the first bay's line, between the breaker and the transformer
    top, bottom = (S.end_point(doc, f"{ct}.{pin}") for pin in ("t1", "t2"))
    assert top[0] == pytest.approx(130, abs=2) and bottom[0] == pytest.approx(130, abs=2) and 190 < top[1] < bottom[1] < 230
    c = check_sld(doc, r.network, r.diagram)
    assert c["valid"] and c["consistent"] and c["drawing_only"] == 2 and c["overlay"]["max_px"] <= 2 * S.ALIGN / S.SCALE
    # taking the CT out of the line breaks the first bay: the check sees it
    cut = copy.deepcopy(doc)
    cut["wires"] = [w for w in cut["wires"] if f"{ct}.t2" not in w["ends"]]
    assert not check_sld(cut, r.network)["consistent"]


def test_check_finds_what_is_wrong():
    r, _ = _convert(1, 4)
    doc, net = r.sld, r.network
    assert S.validate_sld(doc, net) == [] and check_sld(doc, net)["consistent"]

    bad = copy.deepcopy(doc)
    victim = next(e for e in bad["elements"] if e["kind"] == "breaker")
    victim["kind"] = "fuse"
    assert any("is drawn as fuse" in e for e in S.validate_sld(bad, net))
    assert not check_sld(bad, net)["consistent"]

    bad = copy.deepcopy(doc)
    bad["wires"][3]["ends"][0] = "nothing.t1"
    assert any("unknown element nothing" in e for e in S.validate_sld(bad, net))
    bad = copy.deepcopy(doc)
    bad["wires"][3]["ends"][0] = bad["elements"][1]["id"] + ".t9"
    assert any("has no pin t9" in e for e in S.validate_sld(bad, net))
    bad = copy.deepcopy(doc)
    bad["elements"].pop(2)
    errors = S.validate_sld(bad, net)
    assert any("is not drawn" in e for e in errors) and any("unknown element" in e for e in errors)
    bad = copy.deepcopy(doc)
    bad["junctions"][0]["ref"] = "node:nowhere"
    assert any("is not a node of the network" in e for e in S.validate_sld(bad, net))
    bad = copy.deepcopy(doc)
    bad["elements"][0]["id"] = "a.b"
    assert any("bad id" in e for e in S.validate_sld(bad, net))
    bad = copy.deepcopy(doc)
    moved = next(w for w in bad["wires"] if "." in w["ends"][0])
    moved["path"][0][0] += 5
    assert any("does not reach" in e for e in S.validate_sld(bad, net))

    swapped = copy.deepcopy(doc)  # two bays swap their loads' wires: still valid, no longer the network
    loads = [w for w in swapped["wires"] if w["ends"][0].startswith("spot_load_")]
    nop = next(e for e in swapped["elements"] if e.get("state", {}).get("open"))
    nop["state"]["open"] = False
    assert not check_sld(swapped, net)["consistent"] and len(loads) >= 2
    s = summarise_sld([check_sld(doc, net, r.diagram), check_sld(swapped, net)])
    assert (s["sld_valid"], s["sld_consistent"], s["sld_documents"]) == ("2/2", "1/2", 2) and s["sld_overlay_max_px"] <= 12


def test_document_without_traced_ink_is_still_valid():
    """A diagram that was not traced (vision-only reading, here the gold diagram): symbols on their boxes."""
    _, gold = make_sld(4, 4, extras=True)
    net = gold.network("G")
    doc = S.build_sld(net, gold.diagram)
    c = check_sld(doc, net, gold.diagram)
    assert c["valid"] and c["consistent"] and c["drawing_only"] == 2
    assert set(doc["layout"]) == {e["id"] for e in doc["elements"]}
    assert "underlay" not in doc["meta"]["gridplan"]
    graph = sld_graph(doc, net)
    assert sorted(graph[0].values()).count("transformer") == 4


def test_diagram_round_trips_through_the_report():
    r, _ = _convert(0, 3, extras=True)
    again = Diagram.from_dict(json.loads(json.dumps(r.report["diagram"])))
    assert S.overlay_error(r.sld, S.drawn_pins(r.network, again)) == r.report["sld_overlay"]
    assert S.build_sld(r.network, again, underlay=S.gridplan(r.sld)["underlay"])["wires"] == r.sld["wires"]


def test_exports_take_bus_positions_from_the_sld(tmp_path):
    from gridwright_vision.export import write

    r, _ = _convert(1, 4)
    where = S.node_positions(r.sld, r.network)
    assert set(where) == {n["id"] for n in r.network["nodes"]}  # stub nodes sit at their symbol's pin
    files = write(r.network, "csv", tmp_path, "x", r.sld)
    buses = next(f for f in files if f.name.endswith("buses.csv")).read_text(encoding="utf-8").splitlines()
    assert all(len(row.split(",")) >= 4 and row.split(",")[2] != "" for row in buses[1:])


def test_view_page_and_check_command(tmp_path, capsys):
    from gridwright_vision.cli import main
    from gridwright_vision.render import render_network
    from gridwright_vision.view import build_view, scene

    r, _ = _convert(0, 3, extras=True)
    (tmp_path / "t.sld.json").write_text(json.dumps(r.sld), encoding="utf-8")
    (tmp_path / "t.network.json").write_text(json.dumps(r.network), encoding="utf-8")
    (tmp_path / "t.report.json").write_text(json.dumps(r.report, default=str), encoding="utf-8")
    (tmp_path / "old.sld.json").write_text(json.dumps({"format": "gridplan.sld", "format_version": "1.0.0"}), encoding="utf-8")
    cv2.imwrite(str(tmp_path / "t.underlay.jpg"), r.images["underlay"])
    page = build_view(tmp_path).read_text(encoding="utf-8")
    assert "data:image/jpeg;base64," in page and '"name": "t"' in page and "/*DATA*/" not in page and "/*KINDS*/" not in page
    assert '"name": "old"' not in page  # documents of the old format are skipped
    sc = scene(r.sld)
    assert len(sc["symbols"]) == len(r.sld["elements"]) and len(sc["wires"]) == len(r.sld["wires"]) and not sc["unplaced"]
    assert json.dumps(S.symbols()["ct"]["svg"])[1:60] in page  # drawn with the platform's symbols
    assert render_network(r.network, r.sld).shape == (1200, 1600, 3)

    (tmp_path / "old.sld.json").unlink()
    assert main(["check", str(tmp_path), "-o", str(tmp_path / "check.json")]) == 0
    out = capsys.readouterr().out
    assert "t: valid, consistent, 2 drawing-only" in out
    summary = json.loads((tmp_path / "check.json").read_text(encoding="utf-8"))["summary"]
    assert summary["sld_valid"] == "1/1" and summary["sld_consistent"] == "1/1" and summary["sld_overlay_mean_px"] <= 2


def test_eval_reports_the_sld_check(tmp_path, capsys):
    from gridwright_vision.cli import main

    r, gold = _convert(2, 4, hand=True)
    (tmp_path / "a.sld.json").write_text(json.dumps(r.sld), encoding="utf-8")
    (tmp_path / "a.network.json").write_text(json.dumps(r.network), encoding="utf-8")
    (tmp_path / "a.report.json").write_text(json.dumps(r.report, default=str), encoding="utf-8")
    (tmp_path / "a.gold.network.json").write_text(json.dumps(gold.network("A")), encoding="utf-8")
    assert main(["eval", str(tmp_path), str(tmp_path), "-o", str(tmp_path / "eval.json")]) == 0
    assert "SLD valid, consistent, overlay" in capsys.readouterr().out
    summary = json.loads((tmp_path / "eval.json").read_text(encoding="utf-8"))["summary"]
    assert summary["isomorphic"] == "1/1" and summary["sld_valid"] == "1/1" and summary["sld_consistent"] == "1/1"
    assert summary["sld_overlay_pins"] > 20 and summary["sld_overlay_max_px"] <= 12


# ---------------------------------------------------------------- batch-run regressions
def test_empty_box_has_no_components():
    """A mark box outside the image gave OpenCV an empty slice ("Unknown C++ exception")."""
    ink = np.zeros((50, 50), bool)
    assert _components(ink[60:70, 10:20]) == []


def test_ocr_cache_key_for_large_crops():
    """bytes(crop.shape) failed for crops of 256 px or more ("bytes must be in range(0, 256)")."""
    fake = SimpleNamespace(_ocr_cache={}, ocr=SimpleNamespace(read=lambda crop: ("ok", 0.9)))
    big = np.zeros((300, 700), np.uint8)
    assert LocalReader._read(fake, big) == ("ok", 0.9)  # type: ignore[arg-type]


def test_busbar_drawn_as_a_plain_line():
    """Tracing splits a bar at every tee; the collinear pieces together are the busbar."""
    from gridwright_vision.topology import _bar_extent

    bar = [[(0.0, 100.0), (90.0, 100.0)], [(90.0, 100.0), (200.0, 101.0)], [(200.0, 100.0), (320.0, 100.0)]]
    drops = [[(90.0, 100.0), (90.0, 160.0)], [(200.0, 100.0), (200.0, 150.0)]]
    assert _bar_extent(bar + drops, width=800, stroke=2) == (0, 100, 320, 101)
    two_bars = bar + [[(0.0, 300.0), (310.0, 300.0)]]
    assert _bar_extent(two_bars, width=800, stroke=2) is None  # two similar runs: no single bar
    assert _bar_extent(drops, width=800, stroke=2) is None  # short pieces only


def test_rmu_ways_run_from_its_bus():
    """The ways of an RMU are sections between its bus node and each way; the head may lie behind a way, so a
    section can run way -> bus (110kV_substation_wiring: three RMUs drawn inconsistent)."""
    from gridwright_vision.build import build_network
    from gridwright_vision.diagram import Component, Net

    comps = [
        Component("SRC", "source", (90, 0, 110, 20), "GRID", terminals=["A"], terminal_points=[(100, 20)]),
        Component("RMU", "rmu", (60, 60, 140, 100), "RMU-1", terminals=["A", "B"], terminal_points=[(100, 60), (100, 100)]),
        Component("L1", "load", (90, 140, 110, 160), "L1", terminals=["B"], terminal_points=[(100, 140)]),
    ]
    d = Diagram(width=200, height=200, components=comps, nets=[Net("A", (100, 40)), Net("B", (100, 120))])
    net, _ = build_network(d, feeder_code="R")
    assert any(s["to_node"] == "R:RMU.bus" for s in net["sections"])  # a way oriented towards the bus
    doc = S.build_sld(net, d)
    c = check_sld(doc, net, d)
    assert c["valid"] and c["consistent"], c
    bus = next(j["id"] for j in doc["junctions"] if j["ref"] == "node:R:RMU.bus")
    ways = [e["id"] for e in doc["elements"] if e["kind"] == "load-switch"]
    assert len(ways) == 2 and all(any(w["ends"] == [f"{x}.t1", bus] for w in doc["wires"]) for x in ways)
