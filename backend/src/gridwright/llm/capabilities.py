"""What each OpenRouter model accepts, read from OpenRouter's public model list (``GET /models``).

The gateway uses it to shape a request for the model it goes to (docs/voice-agent.md section 10): a request with
audio, video or images goes only to models that take them, and when none of the role's models does, the parts are
left out instead of failing the call; strict JSON is asked only of models that support it.

Unknown means permissive: a model that is not listed (another provider's naming, a list that is not loaded yet, or
read offline) is never filtered and nothing is stripped for it. The list is cached next to the workspace
(``var/llm-models.json``) and read again in the background when it is older than ``llm_capabilities_ttl_hours``.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from gridwright.core.logging import get_logger

log = get_logger(__name__)
Message = dict[str, Any]

MEDIA = ("image", "audio", "video")
# OpenAI-style content part type -> the input kind it needs (OpenRouter's names; input_video is the Responses API's)
PART_KINDS = {"image_url": "image", "input_audio": "audio", "video_url": "video", "input_video": "video"}


def is_free_model(model: str) -> bool:
    """An OpenRouter model that costs nothing (``…:free``, or the ``openrouter/free`` router)."""
    return model.endswith(":free") or model == "openrouter/free"


def media_kinds(messages: Sequence[Message]) -> set[str]:
    """The media kinds (image, audio, video) the messages carry as content parts."""
    kinds: set[str] = set()
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and (kind := PART_KINDS.get(str(part.get("type")))):
                    kinds.add(kind)
    return kinds


def strip_media(messages: Sequence[Message], kinds: set[str]) -> list[Message]:
    """The messages without content parts of ``kinds`` (other parts and messages unchanged, copies)."""
    out: list[Message] = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, list) and any(
            isinstance(p, dict) and PART_KINDS.get(str(p.get("type"))) in kinds for p in content
        ):
            kept = [
                p
                for p in content
                if not (isinstance(p, dict) and PART_KINDS.get(str(p.get("type"))) in kinds)
            ]
            message = {**message, "content": kept or ""}
        out.append(message)
    return out


@dataclass(frozen=True)
class ModelCapabilities:
    id: str
    inputs: frozenset[str]  # text, image, audio, video, file
    tools: bool
    json_schema: bool  # response_format / structured_outputs
    reasoning: bool  # takes the ``reasoning`` parameter
    free: bool
    context_length: int | None = None

    @classmethod
    def from_api(cls, entry: dict[str, Any]) -> ModelCapabilities:
        params = set(entry.get("supported_parameters") or [])
        arch = entry.get("architecture") or {}
        pricing = entry.get("pricing") or {}
        model_id = str(entry.get("id", ""))
        free = is_free_model(model_id) or (
            str(pricing.get("prompt")) == "0" and str(pricing.get("completion")) == "0"
        )
        return cls(
            id=model_id,
            inputs=frozenset(str(m) for m in arch.get("input_modalities") or ["text"]),
            tools="tools" in params,
            json_schema=bool({"response_format", "structured_outputs"} & params),
            reasoning="reasoning" in params,
            free=free,
            context_length=entry.get("context_length"),
        )


class CapabilityRegistry:
    """OpenRouter models by id, from the cache file and, when stale, from ``GET {base_url}/models``."""

    def __init__(
        self,
        cache_path: Path | None,
        *,
        ttl_hours: float = 24.0,
        base_url: str = "https://openrouter.ai/api/v1",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.cache_path = cache_path
        self.ttl_s = max(0.0, ttl_hours) * 3600
        self.base_url = base_url.rstrip("/")
        self.transport = transport
        self.models: dict[str, ModelCapabilities] = {}
        self.fetched_at = 0.0  # wall-clock seconds; 0 = never
        self._load_cache()

    # --- lookups ---------------------------------------------------------------------------------------------
    def get(self, model: str) -> ModelCapabilities | None:
        return self.models.get(model)

    def accepts(self, model: str, kind: str) -> bool | None:
        """Whether ``model`` takes input ``kind`` (image, audio, video); None when the model is unknown."""
        caps = self.models.get(model)
        return None if caps is None else kind in caps.inputs

    def supports_json(self, model: str) -> bool | None:
        caps = self.models.get(model)
        return None if caps is None else caps.json_schema

    # --- loading ---------------------------------------------------------------------------------------------
    def stale(self, now: float | None = None) -> bool:
        return self.ttl_s > 0 and (now or time.time()) - self.fetched_at >= self.ttl_s

    def load(self, data: dict[str, Any], fetched_at: float | None = None) -> None:
        """Take OpenRouter's ``/models`` answer (``{"data": [...]}``)."""
        entries = data.get("data") or []
        self.models = {
            caps.id: caps
            for caps in (ModelCapabilities.from_api(e) for e in entries if isinstance(e, dict))
            if caps.id
        }
        self.fetched_at = fetched_at or time.time()

    async def refresh_if_stale(self) -> bool:
        return await self.refresh() if self.stale() else False

    async def refresh(self) -> bool:
        """Read the model list again; True when it was loaded. Never raises (the old list stays)."""
        if self.ttl_s <= 0:
            return False
        try:
            async with httpx.AsyncClient(timeout=20.0, transport=self.transport, trust_env=False) as client:
                response = await client.get(f"{self.base_url}/models")  # public: no key is sent
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("llm model list not read", error=f"{type(exc).__name__}: {exc}"[:200])
            return False
        self.load(data)
        self._save_cache(data)
        log.info("llm model list read", models=len(self.models))
        return True

    def _load_cache(self) -> None:
        if self.cache_path is None or not self.cache_path.is_file():
            return
        try:
            cached = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.load(cached["models"], float(cached["fetched_at"]))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("llm model list cache unreadable", path=str(self.cache_path), error=str(exc)[:200])

    def _save_cache(self, data: dict[str, Any]) -> None:
        if self.cache_path is None:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"fetched_at": self.fetched_at, "models": data}), encoding="utf-8")
            tmp.replace(self.cache_path)
        except OSError as exc:
            log.warning("llm model list not cached", path=str(self.cache_path), error=str(exc)[:200])
