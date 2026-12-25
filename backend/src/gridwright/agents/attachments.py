"""Chat attachments: photos the user adds to a message (site photos, sketches, single-line diagrams).

An image is uploaded first (``POST /chat/attachments``) and referenced by id when the message is sent.
The bytes live in an :class:`AttachmentStore` (the ``chat_attachment`` table with a database, a folder
next to ``threads.json`` without one); messages keep only the :class:`Attachment` metadata. The images of
the current turn are passed to the vision-capable planner model as ``image_url`` content parts.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field, computed_field

from gridwright.core.errors import NotFoundError, ValidationFailedError

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_PER_MESSAGE = 4
# Leading bytes of each accepted image type; the declared type must match the content.
_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/webp": (b"RIFF",),
}


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class Attachment(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    name: str = "photo"
    media_type: str
    size: int
    created_at: dt.datetime = Field(default_factory=_now)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def url(self) -> str:
        return f"/api/v1/chat/attachments/{self.id}"


def validate_image(media_type: str, data: bytes) -> None:
    """Reject anything that is not a small PNG, JPEG, GIF or WebP image."""
    signatures = _SIGNATURES.get(media_type)
    if signatures is None:
        raise ValidationFailedError(f"Unsupported image type {media_type!r}; use PNG, JPEG, GIF or WebP")
    if not data:
        raise ValidationFailedError("The image is empty")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValidationFailedError(f"Images may be at most {MAX_IMAGE_BYTES // (1024 * 1024)} MB")
    if not data.startswith(signatures) or (media_type == "image/webp" and data[8:12] != b"WEBP"):
        raise ValidationFailedError(f"The file is not a valid {media_type} image")


def data_url(attachment: Attachment, data: bytes) -> str:
    return f"data:{attachment.media_type};base64,{base64.b64encode(data).decode('ascii')}"


class AttachmentStore(Protocol):
    async def put(self, name: str, media_type: str, data: bytes) -> Attachment: ...

    async def get(self, attachment_id: str) -> tuple[Attachment, bytes]: ...

    async def link(self, attachment_ids: list[str], thread_id: str) -> list[Attachment]:
        """Attach uploaded images to a thread and return their metadata (in the given order)."""
        ...


class FileAttachmentStore:
    """Images as files in a folder (development / single node); kept in memory when ``root`` is None."""

    def __init__(self, root: Path | None) -> None:
        self.root = root
        self._memory: dict[str, tuple[Attachment, bytes]] = {}

    async def put(self, name: str, media_type: str, data: bytes) -> Attachment:
        validate_image(media_type, data)
        attachment = Attachment(name=name[:200] or "photo", media_type=media_type, size=len(data))
        if self.root is None:
            self._memory[attachment.id] = (attachment, data)
            return attachment
        root = self.root

        def write() -> None:
            root.mkdir(parents=True, exist_ok=True)
            (root / attachment.id).write_bytes(data)
            (root / f"{attachment.id}.json").write_text(attachment.model_dump_json(), encoding="utf-8")

        await asyncio.to_thread(write)
        return attachment

    async def get(self, attachment_id: str) -> tuple[Attachment, bytes]:
        if attachment_id in self._memory:
            return self._memory[attachment_id]
        if self.root is not None and len(attachment_id) == 32 and attachment_id.isalnum():
            root = self.root

            def read() -> tuple[Attachment, bytes] | None:
                meta = root / f"{attachment_id}.json"
                if not meta.is_file():
                    return None
                attachment = Attachment.model_validate(json.loads(meta.read_text(encoding="utf-8")))
                return attachment, (root / attachment_id).read_bytes()

            found = await asyncio.to_thread(read)
            if found is not None:
                return found
        raise NotFoundError(f"Attachment {attachment_id!r} does not exist")

    async def link(self, attachment_ids: list[str], thread_id: str) -> list[Attachment]:
        return [(await self.get(i))[0] for i in attachment_ids]
