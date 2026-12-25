"""Command line: ``gridwright-vision convert|view|marks|validate|export|check|eval|synth|dataset|train|serve``."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import cv2

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".pdf", ".svg"}


def _all_kinds() -> set[str]:
    from gridwright_vision.sld import symbols

    return set(symbols())


def _inputs(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            out += sorted(f for f in p.iterdir() if f.suffix.lower() in IMAGE_EXT)
        else:
            out.append(p)
    return out


def _dump(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def cmd_convert(a: argparse.Namespace) -> int:
    from gridwright_vision.config import Settings
    from gridwright_vision.pipeline import convert
    from gridwright_vision.render import render_network
    from gridwright_vision.vlm.client import make_client

    s = Settings.from_env(
        provider=a.provider, votes=a.votes, verify_rounds=a.verify_rounds, critic_votes=a.critic_votes,
        models=[m.strip() for m in a.models.split(",")] if a.models else None,
        ocr=a.ocr, detector_weights=a.detector,
    )  # fmt: skip
    exports = [f.strip() for f in (a.export or "").split(",") if f.strip()]
    if a.no_cache:
        s.cache_dir = None
    client = make_client(s)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    failed = 0
    for path in _inputs(a.inputs):
        code = a.code or path.stem.upper().replace(" ", "_")[:40]
        if path.suffix.lower() == ".svg":  # a vector drawing: its geometry is read exactly, no model, no OCR
            from gridwright_vision.exact import read_vector

            try:
                network, sld, report = read_vector(path.read_bytes(), code=code, default_kv=a.kv)
            except Exception as exc:
                failed += 1
                print(f"FAIL {path.name}: {exc}", file=sys.stderr)
                continue
            _dump(out / f"{path.stem}.network.json", network)
            _dump(out / f"{path.stem}.sld.json", sld)
            _dump(out / f"{path.stem}.report.json", report)
            sm = report["summary"]
            ok = not report["schema_errors"]
            print(f"{'OK ' if ok else 'BAD'} {path.name}: vector, {sm['devices']} devices, {sm['nodes']} nodes, "
                  f"{sm['errors']} errors, {sm['warnings']} warnings, {len(report['schema_errors'])} schema errors, "
                  f"{len(report['sld_errors'])} SLD errors, {report['timings_s']}", flush=True)  # fmt: skip
            continue
        if a.reader == "auto" and path.suffix.lower() == ".png":  # an SLD-editor PNG carries its own diagram
            from gridwright_vision.exact import read_embedded

            got_doc = read_embedded(path.read_bytes(), code=code, default_kv=a.kv)
            if got_doc is not None:
                network, sld, report = got_doc
                _dump(out / f"{path.stem}.network.json", network)
                _dump(out / f"{path.stem}.sld.json", sld)
                _dump(out / f"{path.stem}.report.json", report)
                sm = report["summary"]
                print(f"{'OK ' if not report['schema_errors'] else 'BAD'} {path.name}: embedded diagram, {sm['devices']} devices, "
                      f"{sm['nodes']} nodes, {len(report['schema_errors'])} schema errors, {len(report['sld_errors'])} SLD errors", flush=True)  # fmt: skip
                continue
        if a.reader in ("auto", "render"):  # a clean render of the symbol catalogue is read by geometry
            from gridwright_vision.exact import read_render

            try:
                got, facts = read_render(path.read_bytes(), code=code, default_kv=a.kv, ocr=a.ocr or "auto",
                                         force=a.reader == "render",
                                         kinds=None if a.kinds == "mapped" else sorted(_all_kinds()))  # fmt: skip
            except Exception as exc:
                got, facts = None, {"error": str(exc)}
                if a.reader == "render":
                    failed += 1
                    print(f"FAIL {path.name}: {exc}", file=sys.stderr)
                    continue
            if got is not None:
                network, sld, report = got
                _dump(out / f"{path.stem}.network.json", network)
                _dump(out / f"{path.stem}.sld.json", sld)
                _dump(out / f"{path.stem}.report.json", report)
                sm = report["summary"]
                print(f"{'OK ' if not report['schema_errors'] else 'BAD'} {path.name}: render at {facts['scale']} px/unit, "
                      f"{sm['devices']} devices, {sm['nodes']} nodes, cover {facts['mean_cover']}, {sm['warnings']} warnings, "
                      f"{len(report['schema_errors'])} schema errors, {len(report['sld_errors'])} SLD errors, "
                      f"{report['timings_s']}", flush=True)  # fmt: skip
                continue
            if a.reader == "render":
                failed += 1
                print(f"FAIL {path.name}: not a render of the symbol catalogue ({facts})", file=sys.stderr)
                continue
        try:
            r = convert(path, settings=s, client=client, feeder_code=code, mode=a.mode, default_kv=a.kv,
                        underlay_href=f"{path.stem}.underlay.jpg")  # fmt: skip
        except Exception as exc:  # one bad drawing must not stop a batch
            failed += 1
            print(f"FAIL {path.name}: {exc}", file=sys.stderr)
            continue
        _dump(out / f"{path.stem}.network.json", r.network)
        _dump(out / f"{path.stem}.sld.json", r.sld)
        _dump(out / f"{path.stem}.report.json", r.report)
        cv2.imwrite(str(out / f"{path.stem}.underlay.jpg"), r.images["underlay"], [cv2.IMWRITE_JPEG_QUALITY, 85])
        if r.ok:
            from gridwright_vision.export import write

            for fmt in exports:
                write(r.network, fmt, out, path.stem, r.sld)
        if a.images:
            for name, img in r.images.items():
                if name != "underlay":
                    cv2.imwrite(str(out / f"{path.stem}.{name}.png"), img)
            cv2.imwrite(str(out / f"{path.stem}.preview.png"), render_network(r.network, r.sld))
        sm = r.report["summary"]
        print(f"{'OK ' if r.ok else 'BAD'} {path.name}: {sm['devices']} devices, {sm['nodes']} nodes, "
              f"confidence {sm['mean_confidence']}, {sm['errors']} errors, {sm['warnings']} warnings, "
              f"{len(r.report['schema_errors'])} schema errors, {len(r.report['sld_errors'])} SLD errors", flush=True)  # fmt: skip
    return 1 if failed else 0


def cmd_marks(a: argparse.Namespace) -> int:
    from gridwright_vision.image import load, prepare
    from gridwright_vision.ink import analyse, draw_marks

    for path in _inputs(a.inputs):
        prep = prepare(load(path))
        layers = analyse(prep)
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out / f"{path.stem}.marks.png"), draw_marks(prep.color, layers.marks))
        n_sym = sum(1 for m in layers.marks if m.kind == "symbol")
        print(f"{path.name}: {prep.steps} -> {n_sym} symbol marks, {len(layers.marks) - n_sym} lines, "
              f"{len(layers.text_boxes)} text groups")  # fmt: skip
    return 0


def cmd_validate(a: argparse.Namespace) -> int:
    from gridwright_vision.validate import validate

    bad = 0
    for p in map(Path, a.files):
        errs = validate(json.loads(p.read_text(encoding="utf-8")))
        bad += bool(errs)
        print(f"{'OK ' if not errs else 'BAD'} {p}")
        for e in errs[:20]:
            print(f"    {e}")
    return 1 if bad else 0


def cmd_view(a: argparse.Namespace) -> int:
    from gridwright_vision.view import build_view

    print(f"wrote {build_view(a.folder, a.out)}")
    return 0


def cmd_export(a: argparse.Namespace) -> int:
    from gridwright_vision.export import write

    for p in map(Path, a.files):
        net = json.loads(p.read_text(encoding="utf-8"))
        stem = p.name.removesuffix(".json").removesuffix(".network")
        sld_path = p.with_name(f"{stem}.sld.json")
        sld = json.loads(sld_path.read_text(encoding="utf-8")) if sld_path.is_file() else None
        for fmt in a.to.split(","):
            files = write(net, fmt.strip(), a.out or p.parent, stem, sld)
            print(f"{p.name} -> {', '.join(f.name for f in files)}")
    return 0


def cmd_dataset(a: argparse.Namespace) -> int:
    from gridwright_vision.dataset import write_yolo

    counts = write_yolo(a.out, a.n, seed=a.seed, val_frac=a.val)
    print(f"wrote {a.n} sheets to {a.out} (data.yaml); boxes per class:")
    for c, k in counts.items():
        print(f"  {c:22s} {k}")
    return 0


def cmd_train(a: argparse.Namespace) -> int:
    try:
        from ultralytics import YOLO
    except ImportError:
        print("training needs the 'detect' extra: uv sync --extra detect", file=sys.stderr)
        return 2
    model = YOLO(a.model)
    res = model.train(data=a.data, epochs=a.epochs, imgsz=a.imgsz, batch=a.batch, project=a.project, name=a.name,
                      device=a.device, patience=a.patience, exist_ok=True)  # fmt: skip
    best = Path(res.save_dir) / "weights" / "best.pt" if res is not None else None
    print(f"best weights: {best}  (use: gridwright-vision convert ... --provider local --detector {best})")
    return 0


def _check_sld(folder: Path, stem: str) -> dict | None:
    """``check_sld`` of ``<stem>.sld.json`` against ``<stem>.network.json`` (overlay from the report's diagram)."""
    from gridwright_vision.diagram import Diagram
    from gridwright_vision.evaluate import check_sld

    sld_path, net_path, rep_path = (folder / f"{stem}{x}" for x in (".sld.json", ".network.json", ".report.json"))
    if not sld_path.is_file() or not net_path.is_file():
        return None
    doc = json.loads(sld_path.read_text(encoding="utf-8"))
    if doc.get("version") != "1" or "elements" not in doc:
        return {"valid": False, "errors": ["not an SLD document 2.0 (convert the drawing again)"], "consistent": False}
    diagram = None
    if rep_path.is_file():
        stored = json.loads(rep_path.read_text(encoding="utf-8")).get("diagram")
        diagram = Diagram.from_dict(stored) if stored else None
    return check_sld(doc, json.loads(net_path.read_text(encoding="utf-8")), diagram)


def cmd_check(a: argparse.Namespace) -> int:
    from gridwright_vision.evaluate import summarise_sld

    folder = Path(a.folder)
    checks = {}
    for p in sorted(folder.glob("*.sld.json"), key=lambda p: p.name.lower()):
        stem = p.name.removesuffix(".sld.json")
        c = _check_sld(folder, stem)
        if c is None:
            continue
        checks[stem] = c
        o = c.get("overlay") or {}
        print(f"{stem}: {'valid' if c['valid'] else 'INVALID'}, {'consistent' if c['consistent'] else 'INCONSISTENT'}, "
              f"{c.get('drawing_only', 0)} drawing-only, overlay mean {o.get('mean_px')} px max {o.get('max_px')} px "
              f"({o.get('pins', 0)} pins)")  # fmt: skip
        for e in c["errors"][:8]:
            print(f"    {e}")
    summary = summarise_sld(list(checks.values()))
    print(json.dumps(summary, indent=2))
    if a.out:
        _dump(Path(a.out), {"summary": summary, "drawings": checks})
    return 0 if all(c["valid"] and c["consistent"] for c in checks.values()) else 1


def cmd_eval(a: argparse.Namespace) -> int:
    from gridwright_vision.evaluate import compare, summarise

    pred_dir, gold_dir = Path(a.pred), Path(a.gold)
    results = {}
    for g in sorted(gold_dir.glob("*.gold.network.json")):
        stem = g.name[: -len(".gold.network.json")]
        p = pred_dir / f"{stem}.network.json"
        if not p.is_file():
            print(f"missing prediction for {stem}")
            continue
        results[stem] = compare(json.loads(p.read_text(encoding="utf-8")), json.loads(g.read_text(encoding="utf-8")))
        r = results[stem]
        line = (f"{stem}: elements F1 {r['elements']['f1']}, connections F1 {r['connections']['f1']}, "
                f"isomorphic {r['isomorphic']}")  # fmt: skip
        gold_sld, pred_sld = gold_dir / f"{stem}.gold.sld.json", pred_dir / f"{stem}.sld.json"
        if gold_sld.is_file() and pred_sld.is_file():  # the read document against the drawn one
            from gridwright_vision.drawn import compare_documents

            dr = compare_documents(json.loads(pred_sld.read_text(encoding="utf-8")),
                                   json.loads(gold_sld.read_text(encoding="utf-8")))  # fmt: skip
            r["drawn"] = dr
            line += (f"; drawn: kinds {dr['kinds']['f1']}, names {dr['names']['f1']}, params {dr['params']['f1']}, "
                     f"wiring {dr['wiring']['f1']}, {'EXACT' if dr['exact'] else 'not exact'}")  # fmt: skip
        check = None if a.no_check else _check_sld(pred_dir, stem)
        if check is not None:  # the SLD document against its own network
            r["sld"] = check
            o = check.get("overlay") or {}
            line += (f"; SLD {'valid' if check['valid'] else 'INVALID'}, "
                     f"{'consistent' if check['consistent'] else 'INCONSISTENT'}, overlay {o.get('mean_px')}/{o.get('max_px')} px")  # fmt: skip
        print(line)
    summary = summarise(results)
    from gridwright_vision.drawn import summarise_drawn

    drawn = summarise_drawn([r["drawn"] for r in results.values() if r.get("drawn")])
    if drawn:
        summary["drawn"] = drawn
    print(json.dumps(summary, indent=2))
    if a.out:
        _dump(Path(a.out), {"summary": summary, "drawings": results})
    return 0


def cmd_synth(a: argparse.Namespace) -> int:
    from gridwright_vision.synth import make_sld

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for i in range(a.n):
        hand = a.hand or (a.mixed and i % 2 == 1)
        img, gold = make_sld(a.seed + i, 3 + (a.seed + i) % 5, hand=hand, extras=a.extras)
        stem = f"synth_{a.seed + i:03d}{'_hand' if hand else ''}"
        cv2.imwrite(str(out / f"{stem}.png"), img)
        _dump(out / f"{stem}.gold.network.json", gold.network(stem.upper()))
    print(f"wrote {a.n} drawings with golden networks to {out}")
    return 0


def cmd_serve(a: argparse.Namespace) -> int:
    import uvicorn

    uvicorn.run("gridwright_vision.api:app", host=a.host, port=a.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(prog="gridwright_vision", description="Single-line diagram image -> network.schema.json")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("convert", help="convert drawings (files or folders)")
    c.add_argument("inputs", nargs="+")
    c.add_argument("-o", "--out", default="out")
    c.add_argument("--code", help="feeder_code (default: file name)")
    c.add_argument("--mode", choices=["hybrid", "direct"], default="hybrid")
    c.add_argument("--reader", choices=["auto", "render", "sketch"], default="auto",
                   help="auto: a PNG exported by the SLD editor gives back the diagram it carries; a clean render of "
                        "the symbol catalogue (a screenshot) is read by geometry; anything else as a sketch. render / "
                        "sketch force one (render: always the pixels)")
    c.add_argument("--kinds", choices=["mapped", "all"], default="mapped",
                   help="render reader: look for the network-device symbols only (fast), or the whole catalogue")
    c.add_argument("--provider", help="openrouter | openai | anthropic | huggingface | gemini | ollama | local")
    c.add_argument("--models", help="comma-separated ensemble, e.g. 'anthropic::claude-opus-5-5,google/gemini-2.5-pro'")
    c.add_argument("--votes", type=int, help="readings per call (default 3)")
    c.add_argument("--verify-rounds", type=int, help="critic rounds (default 1)")
    c.add_argument("--critic-votes", type=int, help="critics that must agree (default 2)")
    c.add_argument("--kv", type=float, default=11.0, help="source kV when none is written")
    c.add_argument("--images", action="store_true", help="also write marks, reconstruction and preview PNGs")
    c.add_argument("--no-cache", action="store_true")
    c.add_argument("--ocr", help="local reader OCR: auto | rapidocr | easyocr | paddleocr | tesseract | none")
    c.add_argument("--detector", help="local reader: YOLO weights from 'gridwright-vision train' (default: shape rules)")
    c.add_argument("--export", help="also write csv,cim,pandapower next to the network JSON")
    c.set_defaults(fn=cmd_convert)

    vw = sub.add_parser("view", help="HTML page: each drawing with its SLD laid over it (from a convert output folder)")
    vw.add_argument("folder")
    vw.add_argument("-o", "--out", help="HTML file (default <folder>/sld-view.html)")
    vw.set_defaults(fn=cmd_view)

    m = sub.add_parser("marks", help="ink analysis only (no model): numbered candidate marks")
    m.add_argument("inputs", nargs="+")
    m.add_argument("-o", "--out", default="out")
    m.set_defaults(fn=cmd_marks)

    v = sub.add_parser("validate", help="check network JSON files against network.schema.json")
    v.add_argument("files", nargs="+")
    v.set_defaults(fn=cmd_validate)

    x = sub.add_parser("export", help="network JSON -> csv | cim | pandapower")
    x.add_argument("files", nargs="+")
    x.add_argument("--to", default="csv", help="comma-separated: csv,cim,pandapower")
    x.add_argument("-o", "--out", help="output folder (default: next to each file)")
    x.set_defaults(fn=cmd_export)

    ck = sub.add_parser("check", help="SLD documents of a convert output folder: valid, consistent with their "
                        "network, pins on the drawn terminals (needs no gold files)")
    ck.add_argument("folder")
    ck.add_argument("-o", "--out")
    ck.set_defaults(fn=cmd_check)

    e = sub.add_parser("eval", help="compare <name>.network.json with <name>.gold.network.json (and check "
                       "<name>.sld.json against its network)")
    e.add_argument("pred")
    e.add_argument("gold")
    e.add_argument("--no-check", action="store_true", help="skip the SLD-against-its-own-network check")
    e.add_argument("-o", "--out")
    e.set_defaults(fn=cmd_eval)

    s = sub.add_parser("synth", help="write synthetic drawings with golden networks")
    s.add_argument("-o", "--out", default="synth")
    s.add_argument("-n", type=int, default=10)
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--hand", action="store_true", help="all hand-drawn style")
    s.add_argument("--mixed", action="store_true", help="alternate clean and hand-drawn")
    s.add_argument("--extras", action="store_true", help="also draw a CT, a surge arrester and an earth (symbols "
                   "the network has no device for)")
    s.set_defaults(fn=cmd_synth)

    ds = sub.add_parser("dataset", help="synthetic symbol sheets in YOLO format, for training the detector")
    ds.add_argument("-o", "--out", default="data/symbols")
    ds.add_argument("-n", type=int, default=600)
    ds.add_argument("--seed", type=int, default=0)
    ds.add_argument("--val", type=float, default=0.15, help="share of sheets kept for validation")
    ds.set_defaults(fn=cmd_dataset)

    t = sub.add_parser("train", help="fine-tune a YOLO detector on a dataset (needs the 'detect' extra)")
    t.add_argument("data", help="data.yaml from 'gridwright-vision dataset' (or your own, with catalogue class names)")
    t.add_argument("--model", default="yolo11n.pt", help="starting weights, e.g. yolo11s.pt or yolov8n.pt")
    t.add_argument("--epochs", type=int, default=80)
    t.add_argument("--imgsz", type=int, default=1280)
    t.add_argument("--batch", type=int, default=8)
    t.add_argument("--patience", type=int, default=20)
    t.add_argument("--device", default=None, help="cpu, 0, ...")
    t.add_argument("--project", default="runs/detect")
    t.add_argument("--name", default="sld-symbols")
    t.set_defaults(fn=cmd_train)

    sv = sub.add_parser("serve", help="HTTP API (needs the 'api' extra)")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8090)
    sv.set_defaults(fn=cmd_serve)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
