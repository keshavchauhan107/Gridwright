"""The no-language-model path (research.md): shape rules / detector + OCR, rule checks, generic exports and the
synthetic YOLO dataset."""

from __future__ import annotations

import random
import xml.dom.minidom

import cv2
import numpy as np
import pytest

from gridwright_vision import glyphs
from gridwright_vision.checks import check
from gridwright_vision.config import Settings
from gridwright_vision.dataset import make_sheet, write_yolo
from gridwright_vision.diagram import Component, Diagram
from gridwright_vision.evaluate import compare
from gridwright_vision.export import bus_voltages, to_cim, to_csv
from gridwright_vision.image import load, prepare
from gridwright_vision.ink import analyse
from gridwright_vision.labels import designation, keyword_class
from gridwright_vision.local.detector import classify_shape
from gridwright_vision.local.reader import LocalReader
from gridwright_vision.pipeline import convert
from gridwright_vision.recognise import plan_jobs
from gridwright_vision.synth import _Pen, make_sld
from gridwright_vision.vlm.client import RoutingClient, make_client

# classes the shape rules tell apart on their own; the rest differ only by a letter or a label (OCR decides)
SHAPE_CLASSES = ["source", "breaker", "disconnector", "load_break_switch", "fuse", "transformer",
                 "current_transformer", "rmu", "load", "capacitor", "earth"]  # fmt: skip


def _png(img: np.ndarray) -> bytes:
    return cv2.imencode(".png", img)[1].tobytes()


@pytest.mark.parametrize("hand", [False, True])
@pytest.mark.parametrize("cls", SHAPE_CLASSES)
def test_shape_rules_on_glyphs(cls, hand):
    drawer = {**glyphs.SERIES, **glyphs.ENDS}[cls]
    wrong = []
    for s in (0.8, 1.0, 1.3):
        img = np.full((300, 300, 3), 255, np.uint8)
        box, _ = drawer(_Pen(img, random.Random(1), hand), 150, 60, s)
        ink = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) < 128
        got = classify_shape(ink[box[1] : box[3], box[0] : box[2]], 3).cls
        if got != cls:
            wrong.append((s, got))
    assert len(wrong) <= 1, wrong  # one scale may miss in hand style (a wobbly small contact circle)


@pytest.mark.parametrize(
    ("text", "name", "cls"),
    [("CB-1", "CB-1", "breaker"), ("DT-4 250 kVA", "DT-4", "transformer"), ("GRID 33/11 kV", "GRID", "source"),
     ("VCB 630A", "VCB", "breaker"), ("NOP", "NOP", "load_break_switch"), ("PT", "PT", "voltage_transformer"),
     ("250 kVA", None, None), ("L-1", "L-1", None)],
)  # fmt: skip
def test_labels(text, name, cls):
    assert designation(text) == name
    assert keyword_class(text) == cls


def test_local_reader_without_ocr_still_classifies_shapes():
    img, gold = make_sld(0, 3)
    s = Settings(provider="local", models=["local::reader"], votes=1, verify_rounds=0, cache_dir=None, ocr="none")
    r = convert(_png(img), settings=s, client=LocalReader(s))
    got = sorted(c.cls for c in r.diagram.components)
    # without writing, the tie's NOP label (its open state, and what tells a load-break switch from an isolator
    # when its contact circle is this small) is lost; every symbol is still found
    want = sorted("disconnector" if c.cls == "load_break_switch" else c.cls for c in gold.diagram.components)
    assert got == want
    assert r.report["schema_errors"] == []


@pytest.mark.parametrize(("seed", "bays", "hand"), [(0, 3, False), (1, 4, True), (2, 5, False), (5, 3, True)])
def test_local_reader_rebuilds_synthetic_drawings(seed, bays, hand):
    pytest.importorskip("rapidocr_onnxruntime")
    img, gold = make_sld(seed, bays, hand=hand)
    s = Settings(provider="local", models=["local::reader"], votes=1, verify_rounds=0, cache_dir=None, ocr="rapidocr")
    r = convert(_png(img), settings=s, client=make_client(s))
    assert r.report["local_reader"] == {"ocr": "rapidocr", "detector": "shape rules"}
    assert r.report["vision_calls"] == 1
    c = compare(r.network, gold.network())
    assert c["isomorphic"], c


def test_ensemble_routes_local_and_does_not_repeat_it():
    s = Settings(models=["local::reader", "m1"], votes=3, verify_rounds=0, cache_dir=None, ocr="none")
    assert isinstance(make_client(s), RoutingClient)
    img, _ = make_sld(0, 3)
    prep = prepare(load(_png(img)))
    jobs = plan_jobs(prep, analyse(prep), s)
    assert [j.model for j in jobs] == ["local::reader", "m1"]  # the third vote would repeat the local reader


def test_explicit_local_provider_beats_env_models(monkeypatch):
    monkeypatch.setenv("SLDV_MODELS", "openai/gpt-4.1")
    assert Settings.from_env(provider="local").models == ["local::reader"]
    assert Settings.from_env().models == ["openai/gpt-4.1"]


def test_rule_checks():
    d = Diagram(800, 600, components=[
        Component("A", "breaker", (0, 0, 10, 10), name="DT-4", text="DT-4"),
        Component("B", "transformer", (0, 0, 10, 10), name="TR1", text="TR1 300 kVAr", ratings={"kvar": 300.0}),
        Component("C", "load", (0, 0, 10, 10), name="L-1"), Component("D", "load", (0, 0, 10, 10), name="L-1"),
        Component("E", "recloser", (0, 0, 10, 10), name="CB-2", text="CB-2"),
    ])  # fmt: skip
    kinds = [(i.kind, tuple(i.refs)) for i in check(d)]
    assert ("label_mismatch", ("A",)) in kinds
    assert ("rating_mismatch", ("B",)) in kinds
    assert ("missing_rating", ("B",)) in kinds
    assert ("duplicate_name", ("C", "D")) in kinds
    assert ("no_source", ()) in kinds
    assert not any(k == "label_mismatch" and r == ("E",) for k, r in kinds)  # breaker/recloser look alike


def test_exports():
    _, gold = make_sld(1, 4)
    net = gold.network("F1")
    kv, notes = bus_voltages(net)
    assert kv[net["head_node_id"]] == 11.0  # the source bus is labelled 11 kV BUS; written 33 kV is noted
    assert sorted(set(kv.values())) == [0.433, 11.0]
    assert any("assumed" in n for n in notes)
    files = to_csv(net)
    assert files["branches.csv"].count("\n") == len(net["devices"]) + 1
    assert files["loads.csv"].count("\n") == len(net["loads"]) + 1
    doc = xml.dom.minidom.parseString(to_cim(net))
    tags = [e.tagName for e in doc.documentElement.childNodes if e.nodeType == e.ELEMENT_NODE]
    assert tags.count("cim:PowerTransformer") == 4
    assert tags.count("cim:ConnectivityNode") == len(net["nodes"])
    assert "cim:LoadBreakSwitch" in tags and "cim:EnergySource" in tags


def test_pandapower_export_runs_a_load_flow():
    pp = pytest.importorskip("pandapower")
    from gridwright_vision.export import to_pandapower

    _, gold = make_sld(2, 4)
    net = to_pandapower(gold.network("F2"))
    assert len(net.trafo) == 4 and len(net.switch) >= 5
    assert not net.switch.closed.all()  # the NOP tie is open
    pp.runpp(net, numba=False)
    assert net.converged


def test_yolo_dataset(tmp_path):
    counts = write_yolo(tmp_path, 6, seed=3)
    assert (tmp_path / "data.yaml").read_text(encoding="utf-8").count(": ") >= len(glyphs.DETECT_CLASSES)
    labels = list((tmp_path / "labels").rglob("*.txt"))
    assert len(labels) == 6 and len(list((tmp_path / "images").rglob("*.jpg"))) == 6
    for f in labels:
        for row in f.read_text(encoding="utf-8").strip().splitlines():
            k, *xywh = row.split()
            assert 0 <= int(k) < len(glyphs.DETECT_CLASSES)
            assert all(0 <= float(v) <= 1 for v in xywh)
    assert sum(counts.values()) > 30


def test_balanced_sheets_cover_every_class():
    counts = dict.fromkeys(glyphs.DETECT_CLASSES, 0)
    for i in range(12):
        sheet = make_sheet(i, counts)
        h, w = sheet.image.shape[:2]
        assert all(0 <= b[0] < b[2] <= w + 2 and 0 <= b[1] < b[3] <= h + 2 for _, b in sheet.boxes)
    rest = {c: k for c, k in counts.items() if c != "source"}  # at most one source per sheet, above the bus
    assert min(rest.values()) >= 4
    assert max(rest.values()) - min(rest.values()) <= 2


def test_thick_hand_drawn_blade_is_a_disconnector():
    """A blade as thick as the pen skeletonises into a staircase the Hough transform misses (synth_109_hand)."""
    ink = np.zeros((32, 22), np.uint8)
    cv2.line(ink, (3, 2), (19, 29), 1, 6)
    assert classify_shape(ink.astype(bool), 5.7).cls == "disconnector"
    upright = np.zeros((32, 22), np.uint8)
    cv2.line(upright, (11, 2), (11, 29), 1, 6)  # a plain wire stub is no blade
    assert classify_shape(upright.astype(bool), 5.7).cls != "disconnector"


def test_writing_goes_to_the_symbol_it_names():
    """A transformer's label touching the capacitor drawn beside it must not rename the capacitor."""
    from gridwright_vision.local.reader import _text_hint

    assert _text_hint("DT-4") == {"transformer"}
    assert _text_hint("300 kVAr") == {"capacitor"}
    assert _text_hint("630 kVA") == {"transformer", "generator"}
    assert _text_hint("L-3") == set()
    for seed in (103, 113):  # 6-bay hand sheets: before, the capacitor took "DT-4" and was read as a transformer
        img, gold = make_sld(seed, 6, hand=True)
        s = Settings(provider="local", models=["local::reader"], votes=1, verify_rounds=0, cache_dir=None)
        pytest.importorskip("rapidocr_onnxruntime")
        r = convert(_png(img), settings=s, client=make_client(s))
        assert compare(r.network, gold.network())["isomorphic"]
