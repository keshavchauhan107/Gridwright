"""LLM call tracing (llm/trace.py), its metrics (llm/usage.py) and the chat's ``/usage``."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from gridwright.agents import commands
from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.llm.gateway import LLMGateway
from gridwright.llm.trace import MAX_PROMPT, TURN, LlmTracer, Turn, readable
from gridwright.llm.usage import Call, UsageService, failures, percentile, series, summary
from gridwright.main import create_app
from gridwright.store.memory import MemoryStore

API = "/api/v1/chat"
NOW = dt.datetime(2026, 3, 18, 15, 30).astimezone()


def call(hours_ago: float = 0, ms: int = 1000, ok: bool = True, model: str = "m1", tokens: int = 100) -> Call:
    return Call(NOW - dt.timedelta(hours=hours_ago), model, "planner", tokens - 10, 10, tokens, ms, ok,
                None if ok else "HTTP 402")  # fmt: skip


def _gateway(settings: Settings, handler: Any, tracer: LlmTracer) -> LLMGateway:
    settings = settings.model_copy(update={"openrouter_api_keys": [SecretStr("key-aaaa")]})
    return LLMGateway(settings, transport=httpx.MockTransport(handler), tracer=tracer)


async def test_a_call_is_running_and_then_kept_with_its_text(test_settings: Settings) -> None:
    tracer = LlmTracer()
    during: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        during.extend(tracer.live()["running"])
        reply = {"content": "", "tool_calls": [{"id": "1", "function": {"name": "find", "arguments": "{}"}}]}
        usage = {"prompt_tokens": 90, "completion_tokens": 10, "total_tokens": 100, "cost": 0.002}
        return httpx.Response(200, json={"model": "m1", "usage": usage, "choices": [{"message": reply}]})

    gw = _gateway(test_settings, handler, tracer)
    token = TURN.set(Turn("t1", "th1", "Validate it"))
    try:
        await gw.chat([{"role": "user", "content": "hi"}], tools=[{"function": {"name": "find"}}])
    finally:
        TURN.reset(token)
    await gw.close()
    assert [(r["status"], r["provider"], r["question"]) for r in during] == [
        ("running", "openrouter", "Validate it")
    ]
    live = tracer.live()
    assert live["running"] == [] and (live["calls"], live["tokens"], live["cost"]) == (1, 100, 0.002)
    full = tracer.finished[0].full()
    assert full["messages"] == [{"role": "user", "text": "hi"}] and full["tools_offered"] == ["find"]
    assert full["tool_calls"] == [{"name": "find", "arguments": "{}"}] and full["model"] == "m1"


async def test_failed_and_cancelled_calls_do_not_stay_running(test_settings: Settings) -> None:
    tracer = LlmTracer()
    gw = _gateway(test_settings, lambda r: httpx.Response(402, json={"error": "no credit"}), tracer)
    with pytest.raises(DependencyUnavailableError):
        await gw.chat([{"role": "user", "content": "hi"}])
    await gw.close()

    asked = asyncio.Event()

    async def hang(request: httpx.Request) -> httpx.Response:
        asked.set()
        await asyncio.sleep(30)
        return httpx.Response(200)

    gw = _gateway(test_settings, hang, tracer)
    task = asyncio.create_task(gw.chat([{"role": "user", "content": "hi"}]))
    await asked.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await gw.close()
    assert not tracer.running and [c.status for c in tracer.finished] == ["error", "cancelled"]
    assert tracer.errors == 1 and "no credit" in (tracer.finished[0].error or "")
    assert tracer.finished[0].attempts  # what was tried before it gave up


def test_the_trace_keeps_no_media_and_is_bounded() -> None:
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 40_000}}
    kept = readable([{"role": "user", "content": [{"type": "text", "text": "What is this?"}, picture]}])
    assert kept[0]["text"].startswith("What is this?\n[image, about ") and "AAAA" not in kept[0]["text"]
    long = readable([{"role": "user", "content": "x" * 50_000}] * 10)
    assert sum(len(m["text"]) for m in long) < MAX_PROMPT + 500 and long[-1]["role"] == "note"
    tracer = LlmTracer(max_calls=2)
    for _ in range(3):
        tracer.failed(tracer.start("fast", [], None), "x")
    assert len(tracer.finished) == 2 and tracer.calls == 3


async def test_a_report_counts_times_and_groups() -> None:
    calls = [call(1, 400), call(2, 600, model="m2"), call(3, 9000), call(30, 9921, ok=False, tokens=10)]

    async def history(since: dt.datetime | None, limit: int) -> list[Call]:
        return [c for c in calls if since is None or c.at >= since]

    usage = UsageService(LlmTracer(), history)
    r = await usage.report("7d", NOW)
    t = r["totals"]
    assert (t["calls"], t["errors"], t["error_pct"], t["total_tokens"]) == (4, 1, 25.0, 310)
    assert (t["p50_ms"], t["p95_ms"], t["max_ms"]) == (600, 9000, 9000)  # a failed call has no answer time
    assert [(m["model"], m["calls"]) for m in r["models"]] == [("m1", 3), ("m2", 1)]
    assert [(e["error"], e["count"]) for e in r["errors"]] == [("HTTP 402", 1)]
    assert [e["count"] for e in failures([call(1, ok=False), call(2, ok=False), call(3)])] == [2]
    waits = [replace(call(1, ok=False), error=f"local: skipped for {s} s more") for s in (4, 9)]
    assert [e["count"] for e in failures(waits)] == [2]
    assert len(r["calls"]) == 4 and r["calls"][0]["id"] is None  # earlier runs of the app: figures, no text
    assert "**4 calls**" in summary(r) and "1 failed (25 %)" in summary(r)
    assert (await usage.report("today", NOW))["totals"]["calls"] == 3
    assert percentile([], 0.5) is None


async def test_history_is_read_again_only_after_a_call_or_a_while() -> None:
    reads = 0

    async def history(since: dt.datetime | None, limit: int) -> list[Call]:
        nonlocal reads
        reads += 1
        return []

    tracer = LlmTracer()
    usage = UsageService(tracer, history)
    await usage.report("7d")
    await usage.report("7d")
    assert reads == 1
    tracer.failed(tracer.start("fast", [], None), "x")
    await usage.report("7d")
    assert reads == 2


def test_the_series_has_every_step() -> None:
    today = series([call(0), call(15.4)], "today", NOW)
    assert today["step"] == "hour" and [p["calls"] for p in today["points"]] == [1, *[0] * 14, 1]
    week = series([call(0), call(24 * 6)], "7d", NOW)
    assert week["step"] == "day" and [p["calls"] for p in week["points"]] == [1, 0, 0, 0, 0, 0, 1]
    long = series([call(0), call(24 * 100)], "all", NOW)
    assert long["step"] == "week" and sum(p["calls"] for p in long["points"]) == 2
    assert series([], "all", NOW)["points"][0]["calls"] == 0


def test_the_command_takes_a_period() -> None:
    assert commands.plan("/usage")[1] == ("info", {"topic": "usage", "words": ["7d"]})
    assert commands.plan("/metrics month")[1] == ("info", {"topic": "usage", "words": ["30d"]})
    assert "the period is one of today, 7d, 30d, all" in (commands.plan("/usage yesterday")[2] or "")


@pytest.fixture
def client(test_settings: Settings, seeded_store: MemoryStore) -> Iterator[TestClient]:
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        yield c


def test_usage_in_the_chat_and_over_the_api(client: TestClient) -> None:
    def send(text: str) -> dict[str, Any]:
        r = client.post(f"{API}/threads/new/messages", params={"stream": False}, json={"content": text})
        return dict(r.json()["message"])

    message = send("/usage today")
    assert message["content"] == "No AI calls today." and 'UsagePanel("today")' in message["ui"][0]
    send("/feeders")  # a tool run, timed
    report = client.get(f"{API}/usage", params={"period": "today"}).json()
    assert report["source"] == "memory" and report["tools"][0]["calls"] >= 1

    tracer: LlmTracer = client.app.state.services.extras["tracer"]  # type: ignore[attr-defined]
    trace = tracer.start("planner", [{"role": "user", "content": "hello"}], None)
    assert client.get(f"{API}/usage").json()["live"]["running"][0]["id"] == trace.id
    tracer.failed(trace, "no credit")
    detail = client.get(f"{API}/usage/calls/{trace.id}").json()
    assert detail["messages"][0]["text"] == "hello" and detail["error"] == "no credit"
    assert client.get(f"{API}/usage/calls/nope").status_code == 404
    assert client.get(f"{API}/usage", params={"period": "never"}).status_code == 422
    json.dumps(report)
