"""Chat attachments (uploaded photos) in PostgreSQL: one ``chat_attachment`` row per image."""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridwright.agents.attachments import Attachment, validate_image
from gridwright.core.errors import NotFoundError
from gridwright.db.models import ChatAttachmentRow
from gridwright.db.session import transaction


def _attachment(row: ChatAttachmentRow) -> Attachment:
    return Attachment(
        id=row.id, name=row.name, media_type=row.media_type, size=row.size, created_at=row.created_at
    )


class PostgresAttachmentStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def put(self, name: str, media_type: str, data: bytes) -> Attachment:
        validate_image(media_type, data)
        attachment = Attachment(name=name[:200] or "photo", media_type=media_type, size=len(data))
        async with transaction(self.sessions) as session:
            session.add(ChatAttachmentRow(**attachment.model_dump(exclude={"url"}), data=data))
        return attachment

    async def get(self, attachment_id: str) -> tuple[Attachment, bytes]:
        async with self.sessions() as session:
            row = await session.get(ChatAttachmentRow, attachment_id)
            if row is None:
                raise NotFoundError(f"Attachment {attachment_id!r} does not exist")
            return _attachment(row), row.data

    async def link(self, attachment_ids: list[str], thread_id: str) -> list[Attachment]:
        if not attachment_ids:
            return []
        async with transaction(self.sessions) as session:
            columns = [
                getattr(ChatAttachmentRow, c) for c in ("id", "name", "media_type", "size", "created_at")
            ]
            rows = {
                r.id: r
                for r in (
                    await session.execute(select(*columns).where(ChatAttachmentRow.id.in_(attachment_ids)))
                ).all()
            }
            missing = [i for i in attachment_ids if i not in rows]
            if missing:
                raise NotFoundError(f"Attachment {missing[0]!r} does not exist")
            await session.execute(
                update(ChatAttachmentRow)
                .where(ChatAttachmentRow.id.in_(attachment_ids))
                .values(thread_id=thread_id)
            )
        return [Attachment(**rows[i]._mapping) for i in attachment_ids]
