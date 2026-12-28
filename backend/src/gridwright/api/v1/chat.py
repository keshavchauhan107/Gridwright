"""Chat endpoints: threads, photo attachments, streaming turns (Server-Sent Events) and approvals."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, File, Query, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field, model_validator

from gridwright.agents.attachments import MAX_IMAGE_BYTES, MAX_PER_MESSAGE
from gridwright.agents.service import BUILTIN_PLANNER_OPTION, ChatService
from gridwright.agents.threads import Thread, ThreadStore
from gridwright.api.deps import ServicesDep
from gridwright.core.errors import DependencyUnavailableError, NotFoundError, ValidationFailedError
from gridwright.llm.usage import Period, UsageService
from gridwright.services.container import Services
from gridwright.voice.context import ScreenContext

router = APIRouter(prefix="/chat", tags=["chat"])


class MessageIn(BaseModel):
    content: str = Field(default="", max_length=4000)
    attachments: list[str] = Field(default_factory=list, max_length=MAX_PER_MESSAGE)
    # What the user is looking at (docs/voice-control.md section 4); replaces UiContext and keeps its two fields.
    context: ScreenContext | None = None
    model: str | None = Field(
        default=None, max_length=200, description="'<provider>::<model>' to use first; null = automatic"
    )

    @model_validator(mode="after")
    def _not_empty(self) -> MessageIn:
        if not self.content.strip() and not self.attachments:
            raise ValueError("A message needs text or a photo")
        return self


class Decision(BaseModel):
    approve: bool


def _chat(services: Services) -> ChatService:
    chat = services.extras.get("chat")
    if chat is None:
        raise DependencyUnavailableError("Chat is not available")
    return chat


def _threads(services: Services) -> ThreadStore:
    return _chat(services).threads


@router.get("/threads")
async def list_threads(
    services: ServicesDep, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[dict[str, Any]]:
    return [t.brief() for t in await _threads(services).list(limit)]


@router.post("/threads", status_code=201)
async def create_thread(services: ServicesDep) -> dict[str, Any]:
    return (await _threads(services).create()).brief()


@router.get("/threads/{thread_id}", response_model=Thread)
async def get_thread(services: ServicesDep, thread_id: str) -> Thread:
    return await _threads(services).get(thread_id)


@router.delete("/threads/{thread_id}")
async def delete_thread(services: ServicesDep, thread_id: str) -> dict[str, Any]:
    await _threads(services).delete(thread_id)
    return {"deleted": thread_id}


@router.post("/attachments", status_code=201)
async def upload_attachment(services: ServicesDep, file: Annotated[UploadFile, File()]) -> dict[str, Any]:
    """Upload a photo (PNG, JPEG, GIF or WebP, at most 5 MB); send its id with the next message."""
    data = await file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValidationFailedError(f"Images may be at most {MAX_IMAGE_BYTES // (1024 * 1024)} MB")
    attachment = await _chat(services).attachments.put(
        file.filename or "photo", file.content_type or "", data
    )
    return attachment.model_dump(mode="json")


@router.get("/attachments/{attachment_id}")
async def get_attachment(services: ServicesDep, attachment_id: str) -> Response:
    attachment, data = await _chat(services).attachments.get(attachment_id)
    return Response(
        data,
        media_type=attachment.media_type,
        headers={
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _sse(events: AsyncIterator[dict[str, Any]]) -> AsyncIterator[bytes]:
    async for event in events:
        yield f"event: {event['type']}\ndata: {json.dumps(event, default=str)}\n\n".encode()


@router.get("/commands")
async def commands_list() -> dict[str, Any]:
    """Slash commands for the chat box menu (agents/commands.py): name, usage, summary, category, example."""
    from gridwright.agents.commands import COMMANDS

    return {"commands": [c.to_dict() for c in COMMANDS]}


@router.get("/models")
async def models(services: ServicesDep) -> dict[str, Any]:
    """The chat models the user can pick ('auto' tries the configured providers in order).

    The built-in planner is always offered last: rule-based answers at once, without any AI model.
    """
    llm = services.extras.get("llm")
    options = llm.available_models() if llm is not None and hasattr(llm, "available_models") else []
    return {"auto": True, "models": [*options, BUILTIN_PLANNER_OPTION]}


@router.post("/threads/{thread_id}/messages")
async def post_message(
    services: ServicesDep, thread_id: str, body: MessageIn, stream: Annotated[bool, Query()] = True
) -> Any:
    """Run one turn. With ``stream=true`` (default) the response is an SSE stream of agent events."""
    chat = _chat(services)
    target = None if thread_id == "new" else thread_id
    context = body.context.model_dump(exclude_none=True) if body.context else None
    if not stream:
        return await chat.send(target, body.content, context, body.attachments, body.model)
    return StreamingResponse(
        _sse(await chat.stream(target, body.content, context, body.attachments, body.model)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/threads/{thread_id}/actions/{action_id}")
async def decide(services: ServicesDep, thread_id: str, action_id: str, body: Decision) -> dict[str, Any]:
    return await _chat(services).decide(thread_id, action_id, body.approve)


def _usage(services: Services) -> UsageService:
    usage = services.extras.get("usage")
    if usage is None:
        raise DependencyUnavailableError("Usage metrics are not available")
    return usage


@router.get("/usage")
async def usage(services: ServicesDep, period: Period = "7d") -> dict[str, Any]:
    """Metrics of the LLM calls, live and over ``period`` (the chat's ``/usage`` panel, llm/usage.py)."""
    return await _usage(services).report(period)


@router.get("/usage/calls/{call_id}")
async def usage_call(services: ServicesDep, call_id: str) -> dict[str, Any]:
    """One recent call with its prompt, reply and tool calls; kept in memory while the app runs."""
    call = _usage(services).tracer.find(call_id)
    if call is None:
        raise NotFoundError(f"The text of call {call_id!r} is no longer kept")
    return call.full()


@router.get("/status")
async def status(services: ServicesDep) -> dict[str, Any]:
    llm = services.extras.get("llm")
    key_stats = getattr(llm, "key_stats", None)
    return {
        "mode": "+".join(services.settings.llm_providers) if llm else "rule-based",
        "free_only": services.settings.llm_free_only,  # GRIDWRIGHT_LLM_FREE_ONLY: no paid model is ever called
        "keys": key_stats() if key_stats else [],  # with free-model counts per key (free_today, ...)
        "usage": getattr(llm, "usage_by_model", {}),
    }
