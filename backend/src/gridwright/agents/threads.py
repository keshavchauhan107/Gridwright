"""Chat threads: the per-conversation memory of the agents.

A thread keeps the full message history for the UI, a rolling summary for the LLM context, the working
entities (active feeder, substation, last route) and actions waiting for the user's approval.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import uuid
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from gridwright.agents.attachments import Attachment
from gridwright.core.errors import NotFoundError


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class ChatMessage(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    role: Literal["user", "assistant"]
    content: str
    created_at: dt.datetime = Field(default_factory=_now)
    steps: list[dict[str, Any]] = Field(default_factory=list, description="Tool calls made for this answer")
    actions: list[dict[str, Any]] = Field(default_factory=list, description="UI actions (focus feeder, view)")
    suggestions: list[str] = Field(default_factory=list)
    agent: str | None = None
    ui: list[str] = Field(default_factory=list, description="OpenUI Lang programs rendered under the text")
    attachments: list[Attachment] = Field(default_factory=list, description="Photos sent with a user message")
    duration_ms: int | None = Field(default=None, description="How long the answer took (assistant messages)")
    model: str | None = Field(default=None, description="'<provider>::<model>' that answered, or 'planner'")
    fallback: str | None = Field(default=None, description="Why the built-in planner answered (no AI model)")


class PendingAction(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:10])
    tool: str
    arguments: dict[str, Any]
    description: str
    created_at: dt.datetime = Field(default_factory=_now)


class Thread(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    title: str = "New chat"
    created_at: dt.datetime = Field(default_factory=_now)
    updated_at: dt.datetime = Field(default_factory=_now)
    summary: str = ""
    summarised_until: int = 0  # messages before this index are covered by the summary
    entities: dict[str, Any] = Field(default_factory=dict)
    messages: list[ChatMessage] = Field(default_factory=list)
    pending: list[PendingAction] = Field(default_factory=list)

    def brief(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "updated_at": self.updated_at.isoformat(),
            "messages": len(self.messages),
        }


class ThreadStore(Protocol):
    async def create(self, title: str | None = None) -> Thread: ...

    async def get(self, thread_id: str) -> Thread: ...

    async def save(self, thread: Thread) -> None: ...

    async def list(self, limit: int = 50) -> list[Thread]: ...

    async def delete(self, thread_id: str) -> None: ...


class FileThreadStore:
    """Threads kept in memory and persisted to a JSON file (development / single node)."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.threads: dict[str, Thread] = {}
        self._lock = asyncio.Lock()
        if path is not None and path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                self.threads = {t["id"]: Thread.model_validate(t) for t in raw.get("threads", [])}
            except (OSError, ValueError):
                self.threads = {}

    async def _flush(self) -> None:
        if self.path is None:
            return
        data = json.dumps({"threads": [t.model_dump(mode="json") for t in self.threads.values()]})
        path = self.path

        def write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(data, encoding="utf-8")
            os.replace(tmp, path)

        await asyncio.to_thread(write)

    async def create(self, title: str | None = None) -> Thread:
        thread = Thread(title=title or "New chat")
        async with self._lock:
            self.threads[thread.id] = thread
            await self._flush()
        return thread

    async def get(self, thread_id: str) -> Thread:
        thread = self.threads.get(thread_id)
        if thread is None:
            raise NotFoundError(f"Chat thread {thread_id!r} does not exist")
        return thread.model_copy(deep=True)

    async def save(self, thread: Thread) -> None:
        thread.updated_at = _now()
        async with self._lock:
            self.threads[thread.id] = thread.model_copy(deep=True)
            await self._flush()

    async def list(self, limit: int = 50) -> list[Thread]:
        return sorted(self.threads.values(), key=lambda t: t.updated_at, reverse=True)[:limit]

    async def delete(self, thread_id: str) -> None:
        async with self._lock:
            if self.threads.pop(thread_id, None) is None:
                raise NotFoundError(f"Chat thread {thread_id!r} does not exist")
            await self._flush()
