"""HTTP API (``gridwright-vision serve``): POST a drawing, get network.schema.json and its SLD document back.

    POST /convert            multipart file=<image|pdf>, form: feeder_code, mode, votes, verify_rounds, models,
                             provider (``local`` = detector/shape rules + OCR, no language model)
      -> {"network": {...}, "sld": {...}, "report": {...}}
         ``sld`` is the SLD document 2.0: the SLD editor's DiagramFile with ``ref``s into ``network`` and
         ``meta.gridplan`` (docs/sld-document.md), in prepared-image pixels x 0.5. It carries no underlay: this
         route does not return the prepared image.
    POST /validate           JSON body = a network -> {"errors": [...]}
    GET  /schema             network.schema.json
    GET  /health
"""

from __future__ import annotations

from typing import Any

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool

from gridwright_vision import __version__
from gridwright_vision.config import Settings
from gridwright_vision.pipeline import convert
from gridwright_vision.validate import schema, validate
from gridwright_vision.vlm.client import VisionError, make_client

app = FastAPI(title="gridwright-vision", version=__version__)
MAX_BYTES = 25 * 1024 * 1024


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.get("/schema")
def get_schema() -> dict[str, Any]:
    return schema()


@app.post("/validate")
def post_validate(network: dict[str, Any] = Body(...)) -> dict[str, list[str]]:  # noqa: B008
    return {"errors": validate(network)}


@app.post("/convert")
async def post_convert(
    file: UploadFile = File(...),  # noqa: B008
    feeder_code: str = Form("SLD"),
    mode: str = Form("hybrid"),
    votes: int | None = Form(None),
    verify_rounds: int | None = Form(None),
    models: str | None = Form(None),
    provider: str | None = Form(None),
    default_kv: float = Form(11.0),
    reader: str = Form("auto"),
) -> dict[str, Any]:
    """``reader``: ``exact`` returns only an exact reading (a PNG carrying its diagram, an SVG, a clean render of
    the symbol catalogue) and answers 422 ``not_exact`` otherwise. ``auto`` reads an SVG stroke by stroke and a clean render of the symbol catalogue (an exported
    PNG, a screenshot of the editor) by geometry, with no model; anything else, or ``sketch``, goes to the sketch
    pipeline. ``render`` insists on the geometric reader."""
    data = await file.read()
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "file larger than 25 MB")
    if mode not in ("hybrid", "direct"):
        raise HTTPException(422, "mode must be hybrid or direct")
    if reader not in ("auto", "exact", "render", "sketch"):
        raise HTTPException(422, "reader must be auto, exact, render or sketch")
    if reader != "sketch":
        from gridwright_vision.exact import read_embedded, read_render, read_vector
        from gridwright_vision.vector import is_svg

        try:
            if reader in ("auto", "exact") and (got_doc := await run_in_threadpool(read_embedded, data, code=feeder_code, default_kv=default_kv)):
                return {"network": got_doc[0], "sld": got_doc[1], "report": got_doc[2]}
            if is_svg(data):
                network, sld, report = await run_in_threadpool(read_vector, data, code=feeder_code, default_kv=default_kv)
                return {"network": network, "sld": sld, "report": report}
            got, facts = await run_in_threadpool(
                read_render, data, code=feeder_code, default_kv=default_kv, force=reader == "render"
            )
        except (ValueError, OSError, SyntaxError) as exc:
            raise HTTPException(422, f"could not read the drawing: {exc}") from exc
        if got is not None:
            return {"network": got[0], "sld": got[1], "report": got[2]}
        if reader == "render":
            raise HTTPException(422, f"not a render of the symbol catalogue: {facts}")
        if reader == "exact":  # only exact readings: the caller reads sketches its own way
            raise HTTPException(422, {"code": "not_exact", "message": "not a drawing of the platform's symbol catalogue",
                                      "facts": {k: v for k, v in facts.items() if k in ("rendered", "symbols", "mean_cover", "scale")}})
    s = Settings.from_env(
        votes=votes, verify_rounds=verify_rounds, provider=provider,
        models=[m.strip() for m in models.split(",") if m.strip()] if models else None,
    )  # fmt: skip
    try:
        r = await run_in_threadpool(
            convert, data, settings=s, client=make_client(s), feeder_code=feeder_code, mode=mode, default_kv=default_kv
        )
    except VisionError as exc:
        raise HTTPException(502, f"vision model failed: {exc}") from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(422, f"could not read the drawing: {exc}") from exc
    report = {k: v for k, v in r.report.items() if k != "diagram"}
    return {"network": r.network, "sld": r.sld, "report": report}
