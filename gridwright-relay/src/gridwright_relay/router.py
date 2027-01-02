import asyncio
import os
from collections import Counter
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from time import monotonic
from typing import Annotated, Literal, Self

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field, NonNegativeInt, model_validator

from .config import Config, Strict
from .ledger import Ledger
from .providers import Catalog, RouteInfo, completion_request, retry_seconds
from .scheduler import Scheduler


class TextPart(Strict):
    type: Literal["text"]
    text: str = Field(max_length=64000)


class Image(Strict):
    url: str = Field(pattern=r"^data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/]+=*$", max_length=4194304)


class ImagePart(Strict):
    type: Literal["image_url"]
    image_url: Image


class Audio(Strict):
    format: Literal["wav", "mp3"]
    data: str = Field(pattern=r"^[A-Za-z0-9+/]+=*$", max_length=4194304)


class AudioPart(Strict):
    type: Literal["input_audio"]
    input_audio: Audio


class Message(Strict):
    role: Literal["system", "user", "assistant"]
    content: (
        Annotated[str, Field(max_length=64000)]
        | Annotated[list[TextPart | ImagePart | AudioPart], Field(min_length=1, max_length=16)]
    )


class StreamOptions(Strict):
    include_usage: bool


class Chat(Strict):
    model: str
    messages: list[Message] = Field(min_length=1, max_length=64)
    max_tokens: int | None = Field(default=None, gt=0)
    stream: bool = False
    stream_options: StreamOptions | None = None
    temperature: float = Field(default=0.1, ge=0, le=2)

    @model_validator(mode="after")
    def validate_options(self) -> Self:
        if self.stream_options and not self.stream:
            raise ValueError("Stream options require streaming")
        return self


class Answer(BaseModel):
    content: str = Field(min_length=1)
    role: Literal["assistant"] = "assistant"


class Choice(BaseModel):
    message: Answer
    index: int = 0
    finish_reason: str | None = None


class Usage(BaseModel):
    prompt_tokens: NonNegativeInt | None = None
    completion_tokens: NonNegativeInt | None = None
    total_tokens: NonNegativeInt | None = None

    def accounted(self) -> int | None:
        if self.total_tokens is not None:
            return self.total_tokens
        if self.prompt_tokens is not None and self.completion_tokens is not None:
            return self.prompt_tokens + self.completion_tokens
        return None


class Completion(BaseModel):
    model: str
    choices: list[Choice] = Field(min_length=1)
    usage: Usage | None = None


class Delta(BaseModel):
    role: Literal["assistant"] | None = None
    content: str | None = None


class ChunkChoice(BaseModel):
    index: int = 0
    delta: Delta
    finish_reason: str | None = None


class Chunk(BaseModel):
    id: str | None = None
    object: Literal["chat.completion.chunk"] = "chat.completion.chunk"
    created: int | None = None
    model: str
    choices: list[ChunkChoice]
    usage: Usage | None = None


async def chunks(res: httpx.Response) -> AsyncIterator[Chunk]:
    if res.headers.get("content-type", "").split(";")[0].strip().lower() != "text/event-stream":
        raise ValueError("Expected SSE")
    lines: list[str] = []
    seen = False
    async for line in res.aiter_lines():
        if line.startswith("data:"):
            lines.append(line[5:].lstrip())
        elif not line and lines:
            data = "\n".join(lines)
            lines.clear()
            if data == "[DONE]" and seen:
                return
            chunk = Chunk.model_validate_json(data)
            if not chunk.choices and not chunk.usage:
                raise ValueError("Empty chunk")
            seen |= bool(chunk.choices)
            yield chunk
    raise ValueError("Missing stream terminator")


class Router:
    def __init__(self, config: Config, ledger: Ledger, http: httpx.AsyncClient):
        self.cfg = config
        self.schedulers = {name: Scheduler(pool) for name, pool in config.pools.items()}
        self.ledger = ledger
        self.http = http
        self.cursor: Counter[str] = Counter()
        self.cooldown: dict[str, float] = {}
        self.disabled: set[str] = set()
        self.catalog = Catalog(config, ledger, http, self.schedulers)

    async def dispatch(
        self, chat: Chat, local_only: bool, free_only: bool
    ) -> AsyncGenerator[Completion | Chunk]:
        profile = self.cfg.profiles.get(chat.model)
        if not profile:
            raise HTTPException(404, "Unknown profile")
        if chat.max_tokens and chat.max_tokens > profile.max_output:
            raise HTTPException(422, "Output limit exceeded")
        attempts = 0
        limited = False
        # A provider-independent planning estimate. Include encoded media and reserve
        # the requested output ceiling until final usage is available.
        reservation = len(chat.model_dump_json(exclude_none=True).encode()) + (
            chat.max_tokens or profile.max_output
        )
        parts = {p.type for m in chat.messages if isinstance(m.content, list) for p in m.content}
        for name in profile.routes:
            route = self.cfg.routes[name]
            if chat.stream and not route.streaming:
                continue
            # A fresh catalog entry can withdraw a configured input type. It never adds one.
            info = self.catalog.info(name)
            if ("image_url" in parts and not info.images) or ("input_audio" in parts and not info.audio):
                continue
            if route.remote and (local_only or (free_only and not route.free)):
                continue
            if attempts >= self.cfg.max_attempts:
                break
            if self.cooldown.get(route.pool, 0) > monotonic():
                limited = True
                continue
            async with self.schedulers[route.pool].slot(profile) as admitted:
                if not admitted:
                    limited = True
                    continue
                keys = route.keys or [""]
                for _ in range(len(keys)):
                    if attempts >= self.cfg.max_attempts:
                        break
                    if self.cooldown.get(route.pool, 0) > monotonic():
                        limited = True
                        break
                    idx = self.cursor[name]
                    self.cursor[name] = (idx + 1) % len(keys)
                    key = keys[idx]
                    if key and (key in self.disabled or not os.getenv(key)):
                        continue
                    row = await self.ledger.admit(
                        chat.model, name, route.pool, self.cfg.pools[route.pool], reservation
                    )
                    if row is None:
                        limited = True
                        break
                    attempts += 1
                    status = "interrupted"
                    tokens = None
                    emitted = False
                    res = None
                    try:
                        payload = chat.model_dump(exclude_none=True)
                        payload.update(model=route.model, max_tokens=chat.max_tokens or profile.max_output)
                        request = completion_request(self.http, route, key, payload)
                        res = await self.http.send(request, stream=True)
                        status = str(res.status_code)
                        if res.status_code == 429:
                            self.cooldown[route.pool] = monotonic() + retry_seconds(res)
                            limited = True
                            break
                        if res.status_code in (401, 403) and key:
                            self.disabled.add(key)
                            continue
                        # 404: this route has no such model, or no host supporting every parameter.
                        if res.status_code == 404 or res.status_code >= 500:
                            break
                        if res.status_code != 200:
                            raise HTTPException(502, "Upstream rejected request")
                        if chat.stream:
                            status = "interrupted"
                            async for chunk in chunks(res):
                                if chunk.usage:
                                    tokens = chunk.usage.accounted()
                                emitted = True
                                yield chunk
                            status = "200"
                            return
                        result = Completion.model_validate_json(await res.aread())
                        tokens = result.usage.accounted() if result.usage else None
                        yield result
                        return
                    except (httpx.HTTPError, ValueError):
                        status = "upstream_error"
                        if emitted:
                            raise HTTPException(502, "Stream interrupted") from None
                        break
                    finally:
                        try:
                            if res is not None:
                                await res.aclose()
                        finally:
                            await self.ledger.release(row, route.pool, status, tokens)
        if limited:
            raise HTTPException(429, "Route capacity unavailable")
        raise HTTPException(503, "No eligible route available")

    async def refresh(self, name: str, local_only: bool, free_only: bool) -> RouteInfo:
        return await self.catalog.refresh(name, local_only, free_only, self.disabled, self.cooldown)

    async def complete(self, chat: Chat, local_only: bool, free_only: bool) -> Completion:
        if chat.model not in self.cfg.profiles:
            raise HTTPException(404, "Unknown profile")
        try:
            async with asyncio.timeout(self.cfg.profiles[chat.model].deadline):
                async with aclosing(self.dispatch(chat, local_only, free_only)) as replies:
                    result = await anext(replies)
                    assert isinstance(result, Completion)
                    return result
        except TimeoutError:
            raise HTTPException(504, "Deadline exceeded") from None
