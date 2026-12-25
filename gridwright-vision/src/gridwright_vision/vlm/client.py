"""Vision-model clients with structured JSON output.

* OpenAI-compatible chat completions: OpenRouter (default), OpenAI, Hugging Face router, Gemini's OpenAI endpoint,
  and local servers (Ollama, vLLM, LM Studio) for open-weight models such as Qwen2.5-VL.
* Anthropic Messages API (structured output through a forced tool call).

A model entry may name its provider with ``provider::model`` (e.g. ``anthropic::claude-opus-5-5``,
``ollama::qwen2.5vl:72b``), so one ensemble can mix providers. Keys rotate on 401/402/403/429; responses are
cached on disk by request hash, so re-running a drawing costs nothing.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import cv2
import httpx
import numpy as np

from gridwright_vision.config import Settings, _keys, _read_dotenv

BASE_URLS = {
    "openrouter": "https://openrouter.ai/api/v1",
    "openai": "https://api.openai.com/v1",
    "huggingface": "https://router.huggingface.co/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "ollama": "http://localhost:11434/v1",
    "anthropic": "https://api.anthropic.com/v1",
}
_KEY_VARS = {
    "openrouter": "OPENROUTER_API_KEY",
    "openai": "OPENAI_API_KEY",
    "huggingface": "HF_TOKEN",
    "gemini": "GEMINI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}


class VisionError(RuntimeError):
    pass


@dataclass
class Request:
    name: str  # what is being asked (classify, wiring, critic, direct) - also the JSON schema name
    system: str
    text: str
    images: list[np.ndarray]
    schema: dict[str, Any]
    model: str
    temperature: float = 0.0
    tag: str = ""  # varies the cache key between votes of the same model
    meta: dict[str, Any] = field(default_factory=dict)  # for logs and test doubles; never sent to the model


class VisionClient(Protocol):
    usage: list[dict[str, Any]]

    def ask(self, req: Request) -> dict[str, Any]: ...


def encode_image(img: np.ndarray, max_side: int = 2048) -> str:
    h, w = img.shape[:2]
    if max(h, w) > max_side:
        f = max_side / max(h, w)
        img = cv2.resize(img, (round(w * f), round(h * f)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:  # pragma: no cover
        raise VisionError("could not encode image")
    return base64.b64encode(buf.tobytes()).decode()


def extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1)
    start = text.find("{")
    if start < 0:
        raise VisionError(f"no JSON object in model reply: {text[:200]!r}")
    depth, in_str, esc = 0, False, False
    for i, ch in enumerate(text[start:], start):
        if in_str:
            esc = (ch == "\\") and not esc
            if ch == '"' and not esc:
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start : i + 1])
    raise VisionError("model reply has an unterminated JSON object (truncated? raise SLDV_MAX_TOKENS)")


@dataclass
class _Provider:
    name: str
    base_url: str
    keys: list[str]
    cooldown: dict[int, float] = field(default_factory=dict)
    next_key: int = 0

    def key(self) -> tuple[int, str | None]:
        if not self.keys:
            return -1, None
        now = time.monotonic()
        for _ in range(len(self.keys)):
            i = self.next_key % len(self.keys)
            self.next_key += 1
            if self.cooldown.get(i, 0) <= now:
                return i, self.keys[i]
        i = min(self.cooldown, key=self.cooldown.get)
        return i, self.keys[i]


class HttpVisionClient:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        self.s = settings
        self.usage: list[dict[str, Any]] = []
        self._providers: dict[str, _Provider] = {}
        self._http = httpx.Client(timeout=settings.timeout_s, transport=transport)
        self._sleep = time.sleep
        env = {**_read_dotenv(), **os.environ}
        default = settings.provider
        self._providers[default] = _Provider(
            default, settings.base_url or BASE_URLS.get(default, ""), list(settings.api_keys)
        )
        self._env = env

    def _provider(self, model: str) -> tuple[_Provider, str]:
        if "::" in model:
            pname, model = model.split("::", 1)
        else:
            pname = self.s.provider
        if pname not in self._providers:
            env = self._env
            keys = _keys(env.get(f"SLDV_{pname.upper()}_API_KEYS", ""), env.get(f"SLDV_{pname.upper()}_API_KEYS_FILE", ""))
            if not keys and env.get(_KEY_VARS.get(pname, "-")):
                keys = [env[_KEY_VARS[pname]]]
            base = env.get(f"SLDV_{pname.upper()}_BASE_URL") or BASE_URLS.get(pname)
            if not base:
                raise VisionError(f"unknown provider {pname!r}; set SLDV_{pname.upper()}_BASE_URL")
            self._providers[pname] = _Provider(pname, base, keys)
        return self._providers[pname], model

    # ------------------------------------------------------------------ cache
    def _cache_path(self, req: Request) -> Path | None:
        if self.s.cache_dir is None:
            return None
        h = hashlib.sha256()
        for part in (req.model, req.system, req.text, json.dumps(req.schema, sort_keys=True), str(req.temperature), req.tag):
            h.update(part.encode())
        for img in req.images:
            h.update(hashlib.sha256(np.ascontiguousarray(img).tobytes()).digest())
        return Path(self.s.cache_dir) / f"{req.name}-{h.hexdigest()[:24]}.json"

    def ask(self, req: Request) -> dict[str, Any]:
        cache = self._cache_path(req)
        if cache is not None and cache.is_file():
            self.usage.append({"name": req.name, "model": req.model, "cached": True})
            return json.loads(cache.read_text(encoding="utf-8"))
        provider, model = self._provider(req.model)
        t0 = time.monotonic()
        result, usage = self._call(provider, model, req)
        self.usage.append({"name": req.name, "model": req.model, "cached": False,
                           "seconds": round(time.monotonic() - t0, 1), **usage})  # fmt: skip
        if cache is not None:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(result), encoding="utf-8")
        return result

    def _call(self, p: _Provider, model: str, req: Request) -> tuple[dict[str, Any], dict[str, Any]]:
        images = [encode_image(img) for img in req.images]
        last = "no attempt"
        attempts = max(3, len(p.keys) + 2)
        formats = ["json_schema", "json_object", "none"]
        for attempt in range(attempts):
            ki, key = p.key()
            try:
                if p.name == "anthropic":
                    r = self._anthropic(p, key, model, req, images)
                else:
                    r = self._openai(p, key, model, req, images, formats[0])
            except httpx.HTTPError as exc:
                last = f"{type(exc).__name__}: {exc}"
                self._sleep(min(20, 2**attempt))
                continue
            if r.status_code in (401, 402, 403, 429) and ki >= 0:
                p.cooldown[ki] = time.monotonic() + (60 if r.status_code == 429 else 3600)
                last = f"HTTP {r.status_code}: {r.text[:300]}"
                if all(p.cooldown.get(i, 0) > time.monotonic() for i in range(len(p.keys))):
                    break
                continue
            if r.status_code == 400 and p.name != "anthropic" and len(formats) > 1 and "response_format" in r.text.lower():
                formats.pop(0)  # the model or route does not support this structured-output mode
                continue
            if r.status_code >= 500 or r.status_code == 408:
                last = f"HTTP {r.status_code}: {r.text[:300]}"
                self._sleep(min(20, 2**attempt))
                continue
            if r.status_code >= 400:
                raise VisionError(f"{p.name} {model}: HTTP {r.status_code}: {r.text[:500]}")
            body = r.json()
            try:
                return self._parse(p, body)
            except (VisionError, json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
                last = f"unparseable reply: {exc}"
                continue
        raise VisionError(f"{p.name} {model}: gave up after {attempts} attempts ({last})")

    def _openai(self, p: _Provider, key: str | None, model: str, req: Request, images: list[str], fmt: str) -> httpx.Response:
        content: list[dict[str, Any]] = [{"type": "text", "text": req.text}]
        content += [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b}", "detail": "high"}} for b in images]
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": req.system}, {"role": "user", "content": content}],
            "temperature": req.temperature,
            "max_tokens": self.s.max_tokens,
        }
        if fmt == "json_schema":
            payload["response_format"] = {"type": "json_schema",
                                          "json_schema": {"name": req.name, "schema": req.schema, "strict": False}}  # fmt: skip
        elif fmt == "json_object":
            payload["response_format"] = {"type": "json_object"}
        if fmt != "json_schema":
            content[0]["text"] += "\n\nReply with one JSON object matching this JSON Schema:\n" + json.dumps(req.schema)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        if p.name == "openrouter":
            headers |= {"X-Title": "gridwright-vision"}
        return self._http.post(f"{p.base_url.rstrip('/')}/chat/completions", json=payload, headers=headers)

    def _anthropic(self, p: _Provider, key: str | None, model: str, req: Request, images: list[str]) -> httpx.Response:
        content: list[dict[str, Any]] = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b}} for b in images
        ]
        content.append({"type": "text", "text": req.text})
        payload = {
            "model": model,
            "max_tokens": self.s.max_tokens,
            "temperature": req.temperature,
            "system": req.system,
            "messages": [{"role": "user", "content": content}],
            "tools": [{"name": req.name, "description": "Record the reading of the drawing.", "input_schema": req.schema}],
            "tool_choice": {"type": "tool", "name": req.name},
        }
        headers = {"x-api-key": key or "", "anthropic-version": "2023-06-01"}
        return self._http.post(f"{p.base_url.rstrip('/')}/messages", json=payload, headers=headers)

    @staticmethod
    def _parse(p: _Provider, body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        if p.name == "anthropic":
            block = next(b for b in body["content"] if b.get("type") == "tool_use")
            u = body.get("usage", {})
            return block["input"], {"input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens")}
        choice = body["choices"][0]
        text = choice["message"].get("content") or ""
        if isinstance(text, list):
            text = "".join(part.get("text", "") for part in text if isinstance(part, dict))
        if choice.get("finish_reason") == "length":
            raise VisionError("reply truncated at max_tokens")
        u = body.get("usage") or {}
        return extract_json(text), {"input_tokens": u.get("prompt_tokens"), "output_tokens": u.get("completion_tokens"),
                                    "cost": u.get("cost")}  # fmt: skip


class ScriptedClient:
    """Test double: ``responder(request) -> dict``."""

    def __init__(self, responder: Callable[[Request], dict[str, Any]]) -> None:
        self.responder = responder
        self.usage: list[dict[str, Any]] = []
        self.requests: list[Request] = []

    def ask(self, req: Request) -> dict[str, Any]:
        self.requests.append(req)
        self.usage.append({"name": req.name, "model": req.model, "cached": False})
        return self.responder(req)


class RoutingClient:
    """Sends ``local::...`` models to the local reader (detector/shape rules + OCR) and the rest to the HTTP
    client, so one ensemble can mix them."""

    def __init__(self, settings: Settings) -> None:
        from gridwright_vision.local.reader import LocalReader

        self.local = LocalReader(settings)
        self.http = HttpVisionClient(settings) if any(not is_local(m) for m in settings.models) else None

    @property
    def usage(self) -> list[dict[str, Any]]:
        return self.local.usage + (self.http.usage if self.http else [])

    def ask(self, req: Request) -> dict[str, Any]:
        if is_local(req.model):
            return self.local.ask(req)
        if self.http is None:
            raise VisionError(f"no vision-model client for {req.model}")
        return self.http.ask(req)


def is_local(model: str) -> bool:
    """``local::...`` models are read by the local reader, not sent to a vision model."""
    return model.split("::", 1)[0].lower() == "local"


def make_client(settings: Settings) -> VisionClient:
    if settings.provider == "local" or any(is_local(m) for m in settings.models):
        return RoutingClient(settings)
    return HttpVisionClient(settings)
