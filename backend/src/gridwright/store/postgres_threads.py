"""Chat threads (agent sessions) in PostgreSQL: ``chat_thread`` plus one ``chat_message`` row per message."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridwright.agents.attachments import Attachment
from gridwright.agents.threads import ChatMessage, PendingAction, Thread, _now
from gridwright.core.errors import NotFoundError
from gridwright.db.dialect import insert_for
from gridwright.db.models import ChatMessageRow, ChatThreadRow
from gridwright.db.session import transaction


def _thread_values(t: Thread) -> dict[str, Any]:
    return {
        "id": t.id,
        "title": t.title,
        "created_at": t.created_at,
        "updated_at": t.updated_at,
        "summary": t.summary,
        "summarised_until": t.summarised_until,
        "entities": t.entities,
        "pending": [p.model_dump(mode="json") for p in t.pending],
    }


def _message_values(thread_id: str, seq: int, m: ChatMessage) -> dict[str, Any]:
    return {
        "thread_id": thread_id,
        "seq": seq,
        "id": m.id,
        "role": m.role,
        "content": m.content,
        "created_at": m.created_at,
        "agent": m.agent,
        "steps": m.steps,
        "actions": m.actions,
        "suggestions": m.suggestions,
        "ui": m.ui,
        "attachments": [a.model_dump(mode="json") for a in m.attachments],
    }


def _thread(row: ChatThreadRow, messages: list[ChatMessageRow]) -> Thread:
    return Thread(
        id=row.id,
        title=row.title,
        created_at=row.created_at,
        updated_at=row.updated_at,
        summary=row.summary,
        summarised_until=row.summarised_until,
        entities=row.entities or {},
        pending=[PendingAction.model_validate(p) for p in row.pending or []],
        messages=[
            ChatMessage(
                id=m.id,
                role=m.role,
                content=m.content,
                created_at=m.created_at,
                agent=m.agent,
                steps=m.steps or [],
                actions=m.actions or [],
                suggestions=m.suggestions or [],
                ui=m.ui or [],
                attachments=[Attachment.model_validate(a) for a in m.attachments or []],
            )
            for m in messages
        ],
    )


class PostgresThreadStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def create(self, title: str | None = None) -> Thread:
        thread = Thread(title=title or "New chat")
        async with transaction(self.sessions) as session:
            session.add(ChatThreadRow(**_thread_values(thread)))
        return thread

    async def _messages(
        self, session: AsyncSession, thread_ids: list[str]
    ) -> dict[str, list[ChatMessageRow]]:
        rows = (
            await session.scalars(
                select(ChatMessageRow)
                .where(ChatMessageRow.thread_id.in_(thread_ids))
                .order_by(ChatMessageRow.thread_id, ChatMessageRow.seq)
            )
        ).all()
        out: dict[str, list[ChatMessageRow]] = {t: [] for t in thread_ids}
        for r in rows:
            out[r.thread_id].append(r)
        return out

    async def get(self, thread_id: str) -> Thread:
        async with self.sessions() as session:
            row = await session.get(ChatThreadRow, thread_id)
            if row is None:
                raise NotFoundError(f"Chat thread {thread_id!r} does not exist")
            messages = await self._messages(session, [thread_id])
        return _thread(row, messages[thread_id])

    async def save(self, thread: Thread, *, touch: bool = True) -> None:
        if touch:  # imports keep the original timestamp
            thread.updated_at = _now()
        values = _thread_values(thread)
        async with transaction(self.sessions) as session:
            stmt = insert_for(session, ChatThreadRow).values(values)
            await session.execute(
                stmt.on_conflict_do_update(
                    index_elements=["id"], set_={k: stmt.excluded[k] for k in values if k != "id"}
                )
            )
            rows = [_message_values(thread.id, i, m) for i, m in enumerate(thread.messages)]
            for start in range(0, len(rows), 1000):  # stay below the driver's bind-parameter limit
                msg = insert_for(session, ChatMessageRow).values(rows[start : start + 1000])
                await session.execute(
                    msg.on_conflict_do_update(
                        index_elements=["thread_id", "seq"],
                        set_={k: msg.excluded[k] for k in rows[0] if k not in ("thread_id", "seq")},
                    )
                )
            await session.execute(
                delete(ChatMessageRow).where(
                    ChatMessageRow.thread_id == thread.id, ChatMessageRow.seq >= len(rows)
                )
            )

    async def list(self, limit: int = 50) -> list[Thread]:
        async with self.sessions() as session:
            rows = (
                await session.scalars(
                    select(ChatThreadRow).order_by(ChatThreadRow.updated_at.desc()).limit(limit)
                )
            ).all()
            messages = await self._messages(session, [r.id for r in rows])
        return [_thread(r, messages[r.id]) for r in rows]

    async def count(self) -> int:
        async with self.sessions() as session:
            return int(await session.scalar(select(func.count()).select_from(ChatThreadRow)) or 0)

    async def delete(self, thread_id: str) -> None:
        async with transaction(self.sessions) as session:
            result = await session.execute(delete(ChatThreadRow).where(ChatThreadRow.id == thread_id))
            if result.rowcount == 0:  # type: ignore[attr-defined]
                raise NotFoundError(f"Chat thread {thread_id!r} does not exist")
