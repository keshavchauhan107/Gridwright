from __future__ import annotations

import json

import httpx
import numpy as np
import pytest

from gridwright_vision.config import Settings
from gridwright_vision.ratings import parse
from gridwright_vision.vlm.client import HttpVisionClient, Request, VisionError, extract_json


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("DT-4 250 kVA 11/0.433 kV", {"kva": 250.0, "kv": 11.0, "kv_ratio": [11.0, 0.433]}),
        ("20 MVA 132/33KV", {"kva": 20000.0, "kv": 132.0}),
        ("CAP 300 kVAr", {"kvar": 300.0}),
        ("300 sq mm XLPE 1.2 km", {"cross_section_mm2": 300.0, "length_m": 1200.0}),
        ("LBS N/O", {"normally_open": True}),
        ("VCB 630A", {"current_a": 630.0}),
        ("415 V", {"kv": 0.415}),
        ("1-ph 25 kVA", {"phases": 1, "kva": 25.0}),
    ],
)
def test_ratings(text, expected):
    got = parse(text)
    for k, v in expected.items():
        assert got[k] == v, (text, got)


def test_ratings_do_not_misread():
    assert "kva" not in parse("CAP 300 kVAr")
    assert "length_m" not in parse("10 MVA")
    assert "normally_open" not in parse("N/C")


def test_extract_json_variants():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Sure! {"a": {"b": "}"}} done') == {"a": {"b": "}"}}
    with pytest.raises(VisionError):
        extract_json('{"a": [1, 2')


def _req(**kw) -> Request:
    return Request(name="classify", system="s", text="t", images=[np.zeros((8, 8, 3), np.uint8)],
                   schema={"type": "object"}, model=kw.get("model", "m"))  # fmt: skip


def _ok(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 10, "completion_tokens": 5}})  # fmt: skip


def test_client_rotates_keys_on_402_and_falls_back_from_json_schema(tmp_path):
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        key = request.headers["authorization"].split()[-1]
        fmt = (body.get("response_format") or {}).get("type", "none")
        seen.append((key, fmt))
        if key == "k1":
            return httpx.Response(402, json={"error": "no credit"})
        if fmt == "json_schema":
            return httpx.Response(400, json={"error": "response_format json_schema is not supported"})
        return _ok('{"marks": []}')

    s = Settings(provider="openrouter", api_keys=["k1", "k2"], cache_dir=tmp_path)
    c = HttpVisionClient(s, transport=httpx.MockTransport(handler))
    c._sleep = lambda _s: None
    assert c.ask(_req()) == {"marks": []}
    assert ("k1", "json_schema") in seen and ("k2", "json_object") in seen
    n = len(seen)
    assert c.ask(_req()) == {"marks": []}  # served from the cache
    assert len(seen) == n and c.usage[-1]["cached"] is True


def test_client_anthropic_tool_call(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/messages")
        body = json.loads(request.content)
        assert body["tool_choice"] == {"type": "tool", "name": "classify"}
        return httpx.Response(200, json={"content": [{"type": "tool_use", "name": "classify", "input": {"ok": True}}],
                                         "usage": {"input_tokens": 1, "output_tokens": 1}})  # fmt: skip

    s = Settings(provider="openrouter", api_keys=["x"], cache_dir=None)
    c = HttpVisionClient(s, transport=httpx.MockTransport(handler))
    c._env["ANTHROPIC_API_KEY"] = "a"
    assert c.ask(_req(model="anthropic::claude-test")) == {"ok": True}


def test_client_gives_up_when_every_key_is_out_of_credit():
    s = Settings(provider="openrouter", api_keys=["k1", "k2"], cache_dir=None)
    c = HttpVisionClient(s, transport=httpx.MockTransport(lambda r: httpx.Response(402, json={})))
    c._sleep = lambda _s: None
    with pytest.raises(VisionError, match="402"):
        c.ask(_req())


def test_large_square_breaker_and_transparent_png_are_marked():
    import cv2
    from PIL import Image
    import io

    from gridwright_vision.image import load, prepare
    from gridwright_vision.ink import analyse

    img = np.zeros((1100, 1600, 4), np.uint8)  # transparent background, black ink
    cv2.line(img, (800, 50), (800, 400), (0, 0, 0, 255), 6)
    cv2.rectangle(img, (730, 400), (870, 540), (0, 0, 0, 255), 6)  # sides far longer than a wire stroke minimum
    cv2.line(img, (800, 540), (800, 1000), (0, 0, 0, 255), 6)
    buf = io.BytesIO()
    Image.fromarray(img, "RGBA").save(buf, "PNG")
    layers = analyse(prepare(load(buf.getvalue())))
    sym = [m for m in layers.marks if m.kind == "symbol"]
    assert any(m.box[0] <= 735 and m.box[2] >= 865 and m.box[1] <= 405 and m.box[3] >= 535 for m in sym), sym
