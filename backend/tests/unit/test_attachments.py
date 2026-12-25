from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gridwright.agents.attachments import FileAttachmentStore, validate_image
from gridwright.agents.service import PHOTOS_NEED_LLM
from gridwright.config import Settings
from gridwright.core.errors import NotFoundError, ValidationFailedError
from gridwright.llm.gateway import LLMResponse, ScriptedLLM
from gridwright.main import create_app
from gridwright.services.container import Services
from gridwright.store.memory import MemoryStore

from .test_agents import chat_service

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


class TestValidation:
    def test_accepts_known_images(self) -> None:
        validate_image("image/png", PNG)
        validate_image("image/jpeg", b"\xff\xd8\xff\xe0" + b"\x00" * 8)
        validate_image("image/webp", b"RIFF\x00\x00\x00\x00WEBPVP8 ")

    @pytest.mark.parametrize(
        ("media_type", "data"),
        [
            ("image/svg+xml", b"<svg/>"),  # scripts in SVG: never accepted
            ("image/png", b"GIF89a..."),  # declared type must match the content
            ("image/png", b""),
            ("image/png", PNG + b"\x00" * (5 * 1024 * 1024)),
        ],
        ids=["svg", "mismatch", "empty", "too-large"],
    )
    def test_rejects(self, media_type: str, data: bytes) -> None:
        with pytest.raises(ValidationFailedError):
            validate_image(media_type, data)


async def test_file_store_round_trip(tmp_path: Path) -> None:
    store = FileAttachmentStore(tmp_path / "attachments")
    saved = await store.put("site.png", "image/png", PNG)
    again = FileAttachmentStore(tmp_path / "attachments")  # a restart reads the folder back
    attachment, data = await again.get(saved.id)
    assert (attachment.name, data) == ("site.png", PNG)
    assert attachment.url == f"/api/v1/chat/attachments/{saved.id}"
    with pytest.raises(NotFoundError):
        await again.get("../ws.nahb")


class TestPhotoTurns:
    async def test_llm_sees_the_photo_of_the_current_turn_only(
        self, services: Services, tmp_path: Any
    ) -> None:
        llm = ScriptedLLM([LLMResponse(content="A pole-mounted DT."), LLMResponse(content="Noted.")])
        chat = chat_service(services, llm, tmp_path)
        photo = await chat.attachments.put("pole.png", "image/png", PNG)
        first = await chat.send(None, "What is this?", attachment_ids=[photo.id])
        user = llm.calls[0][-1]
        assert user["content"][0] == {"type": "text", "text": "What is this?"}
        assert user["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")

        await chat.send(first["thread_id"], "Thanks")
        earlier = llm.calls[1][-3]  # the first question, now only named
        assert earlier["content"] == "What is this?\n[Photos: pole.png]"
        thread = await chat.threads.get(first["thread_id"])
        assert thread.messages[0].attachments[0].id == photo.id

    async def test_rule_planner_says_it_cannot_read_photos(self, services: Services, tmp_path: Any) -> None:
        chat = chat_service(services, None, tmp_path)
        photo = await chat.attachments.put("pole.png", "image/png", PNG)
        reply = await chat.send(None, "", attachment_ids=[photo.id])
        assert reply["message"]["content"] == PHOTOS_NEED_LLM
        assert (await chat.threads.get(reply["thread_id"])).title == "pole.png"


@pytest.fixture
def api(test_settings: Settings, seeded_store: MemoryStore) -> Iterator[TestClient]:
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        yield c


def test_attachment_api(api: TestClient) -> None:
    uploaded = api.post("/api/v1/chat/attachments", files={"file": ("site.png", PNG, "image/png")})
    assert uploaded.status_code == 201
    photo = uploaded.json()
    image = api.get(photo["url"])
    assert image.content == PNG and image.headers["content-type"] == "image/png"

    bad = api.post("/api/v1/chat/attachments", files={"file": ("x.svg", b"<svg/>", "image/svg+xml")})
    assert bad.status_code == 422
    assert api.post("/api/v1/chat/threads/new/messages", json={"content": " "}).status_code == 422

    threads = len(api.get("/api/v1/chat/threads").json())
    missing = api.post("/api/v1/chat/threads/new/messages", json={"content": "hi", "attachments": ["nope"]})
    assert missing.status_code == 404
    assert len(api.get("/api/v1/chat/threads").json()) == threads  # no empty thread left behind

    with api.stream(
        "POST", "/api/v1/chat/threads/new/messages", json={"content": "", "attachments": [photo["id"]]}
    ) as r:
        body = "".join(r.iter_text())
    events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
    thread = api.get(f"/api/v1/chat/threads/{events[-1]['thread_id']}").json()
    assert thread["messages"][0]["attachments"][0]["url"] == photo["url"]
