"""Live progress: streamed vision replies, the sketch reading stages, and what the chat shows per step."""

from __future__ import annotations

import json
from typing import Any

import httpx
import numpy as np

from gridwright.agents.narrate import describe, summarise
from gridwright.config import Settings
from gridwright.llm.gateway import LLMResponse, OpenRouterClient, ScriptedLLM, tool_call
from gridwright.llm.partial_json import ArrayItems, salvage
from gridwright.services.container import Services
from gridwright.sketch.catalogue import builtin_catalogue
from gridwright.sketch.detect import DetectedSymbol, StaticDetector, VlmDetector
from gridwright.sketch.live import LiveStage
from gridwright.sketch.service import SketchService, tally
from gridwright.sketch.store import FileSketchStore, JobStatus
from tests.fixtures.sketches import feeder_sketch

from .test_agents import chat_service
from .test_llm_geo import _settings

CATALOGUE = builtin_catalogue()


def _symbol(i: int, kind: str = "breaker") -> dict[str, Any]:
    return {"id": f"S{i}", "symbol": kind, "box": [10 * i, 10, 10 * i + 8, 18], "confidence": 0.9,
            "label": f"CB{i}", "text": "a \"quoted\" {brace} [x]"}  # fmt: skip


def _reply(n: int) -> str:
    return json.dumps(
        {
            "symbols": [_symbol(i) for i in range(1, n + 1)],
            "links": [{"a": "S1", "b": "S2", "confidence": 0.8}],
            "texts": [],
            "feeder_name": None,
            "voltage_kv": None,
            "notes": [],
        }
    )


class TestArrayItems:
    def test_items_arrive_as_they_close(self) -> None:
        text = _reply(3)
        reader = ArrayItems("symbols")
        seen = []
        for end in range(0, len(text) + 1, 7):
            seen += [s["id"] for s in reader.feed(text[:end])]
        seen += [s["id"] for s in reader.feed(text)]
        assert seen == ["S1", "S2", "S3"] and reader.done
        assert reader.items[0]["text"] == 'a "quoted" {brace} [x]'  # braces inside strings are not structure

    def test_a_retried_reply_starts_again(self) -> None:
        reader = ArrayItems("symbols")
        assert len(reader.feed(_reply(2))) == 2
        assert len(reader.feed('{"symbols": [')) == 0  # shorter text: a new attempt
        assert [s["id"] for s in reader.feed(_reply(1))] == ["S1"]

    def test_salvage_keeps_complete_items_of_a_cut_reply(self) -> None:
        text = _reply(4)
        cut = text[: text.index('"S4"') + 20]  # inside the fourth symbol
        out = salvage(cut, ("symbols", "links"))
        assert [s["id"] for s in out["symbols"]] == ["S1", "S2", "S3"] and out["links"] == []


class TestStreamingGateway:
    async def test_streamed_reply_is_reported_as_it_grows(self, test_settings: Settings) -> None:
        chunks = ["Hel", "lo ", "world"]
        body = "".join(
            f"data: {json.dumps({'model': 'm-1', 'choices': [{'delta': {'content': c}}]})}\n\n"
            for c in chunks
        )
        body = ": OPENROUTER PROCESSING\n\n" + body
        body += f"data: {json.dumps({'choices': [{'delta': {}, 'finish_reason': 'stop'}], 'usage': {'total_tokens': 9}})}\n\n"
        body += "data: [DONE]\n\n"
        requests: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(json.loads(request.content))
            return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

        client = OpenRouterClient(_settings(test_settings), transport=httpx.MockTransport(handler))
        texts: list[str] = []

        async def on_text(t: str) -> None:
            texts.append(t)

        response = await client.chat([{"role": "user", "content": "hi"}], on_text=on_text, max_tokens=9000)
        assert response.content == "Hello world" and response.model == "m-1"
        assert response.usage == {"total_tokens": 9} and response.finish_reason == "stop"
        assert texts == ["", "Hel", "Hello ", "Hello world"]
        assert requests[0]["stream"] is True and requests[0]["max_tokens"] == 9000
        await client.close()

    async def test_streamed_errors_rotate_keys(self, test_settings: Settings) -> None:
        keys: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            keys.append(request.headers["Authorization"][-4:])
            if len(keys) == 1:
                return httpx.Response(429, json={"error": "slow down"})
            chunk = {"choices": [{"delta": {"content": "ok"}}]}
            return httpx.Response(200, text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")

        client = OpenRouterClient(_settings(test_settings), transport=httpx.MockTransport(handler))

        async def ignore(_: str) -> None:
            return None

        response = await client.chat([{"role": "user", "content": "hi"}], on_text=ignore)
        assert response.content == "ok" and keys == ["aaaa", "bbbb"]
        await client.close()


class TestStreamedDetection:
    async def test_symbols_are_reported_one_by_one(self) -> None:
        llm = ScriptedLLM([LLMResponse(content=_reply(5))])
        seen: list[DetectedSymbol] = []

        async def on_symbol(s: DetectedSymbol) -> None:
            seen.append(s)

        result = await VlmDetector(llm).detect(np.full((500, 800), 255, np.uint8), CATALOGUE, on_symbol)
        assert [s.id for s in seen] == [s.id for s in result.symbols] == ["S1", "S2", "S3", "S4", "S5"]
        assert seen[0].bbox == result.symbols[0].bbox  # same pixel boxes as the final result

    async def test_a_cut_off_reply_keeps_what_arrived(self) -> None:
        llm = ScriptedLLM([LLMResponse(content=_reply(6)[:-150])])
        result = await VlmDetector(llm).detect(np.full((500, 800), 255, np.uint8), CATALOGUE)
        assert len(result.symbols) == 5 and "cut off" in result.notes[0]
        capped = ScriptedLLM([LLMResponse(content=_reply(6)[:-150], finish_reason="length")])
        result = await VlmDetector(capped).detect(np.full((500, 800), 255, np.uint8), CATALOGUE)
        assert "output limit" in result.notes[0] and "credit" in result.notes[0]


def test_tally_reads_naturally() -> None:
    assert (
        tally(["breaker", "breaker", "fuse", "busbar"], CATALOGUE) == "2 circuit breakers, 1 fuse, 1 busbar"
    )


class TestLiveReading:
    async def test_stages_symbols_and_wires_are_published(self, services: Services) -> None:
        service = SketchService(services, FileSketchStore(None), StaticDetector(feeder_sketch().detections))
        job = await service.create(feeder_sketch().png, "image/png", "sld.png")
        events: list[LiveStage] = []

        async def on_progress(stage: LiveStage) -> None:
            events.append(stage)

        job = await service.run(job.id, on_progress=on_progress)
        assert job.status is JobStatus.NEEDS_REVIEW
        live = service.live(job.id)
        assert live is not None and live.width and live.height
        assert len(live.symbols) == len(feeder_sketch().detections.symbols) and live.wires
        status = {s.key: s.status for s in live.stages}
        assert status["check"] == "skipped"
        assert all(v == "done" for k, v in status.items() if k != "check"), status
        order = list(dict.fromkeys(e.key for e in events if e.status == "running"))
        assert order == ["preprocess", "detect", "wires", "connect", "ratings", "build", "validate"]
        detect = live.stage("detect")
        assert detect.detail and "symbols" in detect.detail and detect.seconds is not None
        assert "to resolve" in (live.stage("validate").detail or "")
        view = await service.view(job.id)
        assert view.live is live and view.ir is not None

    async def test_a_failed_reading_marks_its_stage(self, services: Services) -> None:
        service = SketchService(services, FileSketchStore(None))  # no vision model
        job = await service.run((await service.create(feeder_sketch().png, "image/png")).id)
        view = await service.view(job.id)
        assert job.status is JobStatus.FAILED and view.live is not None
        detect = view.live.stage("detect")
        assert detect.status == "error" and "vision model" in (detect.detail or "")
        assert view.live.stage("preprocess").status == "done"


async def test_chat_opens_the_review_at_once_and_narrates_the_reading(
    services: Services, tmp_path: Any
) -> None:
    llm = ScriptedLLM([tool_call("import_sld_sketch", feeder_name="Live"), LLMResponse(content="Read it.")])
    chat = chat_service(services, llm, tmp_path)
    services.extras["chat"] = chat
    services.extras["sketches"] = SketchService(
        services, FileSketchStore(None), StaticDetector(feeder_sketch().detections)
    )
    photo = await chat.attachments.put("sld.png", "image/png", feeder_sketch().png)
    reply = await chat.send(None, "Make this digital", attachment_ids=[photo.id])
    events = reply["events"]
    kinds = [e["type"] for e in events]
    opened = kinds.index("action")
    assert events[opened]["action"]["type"] == "open_sketch"
    assert opened < kinds.index("progress")  # the panel opens before the reading starts
    running = next(e for e in events if e["type"] == "tool" and e["status"] == "running")
    assert running["title"] == "Reading the hand-drawn single-line diagram (Live) and building it digitally"
    progress = [e for e in events if e["type"] == "progress"]
    assert {e["key"] for e in progress} >= {"preprocess", "detect", "wires", "build", "validate"}
    step = reply["message"]["steps"][0]
    assert step["title"] == running["title"] and step["summary"].startswith("Read ")
    assert any(d.startswith("Reading symbols and handwriting: ") for d in step["details"])
    assert len(step["details"]) == len({e["key"] for e in progress})  # one line per stage, the latest text
    assert [a["type"] for a in reply["message"]["actions"]].count("open_sketch") == 1


def test_titles_and_summaries_name_what_was_done() -> None:
    assert describe("validate_feeder", {"feeder": "RVSD-11KV-013272"}) == (
        "Validating RVSD-11KV-013272 against the planning rules"
    )
    assert describe("create_feeder", {"substation": "RIVERSIDE GRID", "destination_query": "Elm Grove",
                                      "dt_count": 20, "rmu_count": 2}) == (
        "Designing a feeder from RIVERSIDE GRID to Elm Grove (20 DTs, 2 RMUs)"
    )  # fmt: skip
    assert describe("unknown_tool", {}) == "Unknown tool"
    assert summarise("validate_feeder", {"passed": False, "counts": {"error": 2, "warning": 1}}) == (
        "Failed: 2 errors, 1 warnings"
    )
    assert summarise("list_feeders", {"error": "No substation"}) == "Failed: No substation"
