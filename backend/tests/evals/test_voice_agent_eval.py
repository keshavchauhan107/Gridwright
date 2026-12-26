"""The voice agent on a set of spoken commands, against the configured voice models (docs/voice-agent.md section 14).

Live only: ``GRIDWRIGHT_EVAL_VOICE_LIVE=1`` runs every item of a set with the real gateway and voice settings
(backend/.env: models, key, free-only, ``voice_agent`` mode), paced under the free per-minute limit.
``GRIDWRIGHT_EVAL_VOICE_SET``:

* ``control`` (default): the tuning set. The prompt is tuned on it and shows some of its sentences, so its score is a
  regression check, not an accuracy. Asserted: exact >= 95 %.
* ``holdout``: phrasings the prompt never shows (a test checks it). Measured and reported, never tuned on.

Without audio, each sentence goes through ``VoiceRuntime.decide`` as a transcript. ``GRIDWRIGHT_EVAL_VOICE_AUDIO=<dir>``
runs the stream's pipeline instead: ``item_NN.wav`` is heard at speech_end, a view change counts as applied at once, and
the transcript (``item_NN.txt``, Whisper's own text, else the sentence) then confirms, corrects or decides. ``exact`` is
what the user ends up with, a wrong move that was corrected afterwards counts as a miss (``corrected``). The report is
printed (pytest -s) and written to backend/var/voice-eval.json.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import statistics
import time
from pathlib import Path
from typing import Any

import pytest

from gridwright.config import BACKEND_DIR, Settings
from gridwright.llm.gateway import LLMGateway
from gridwright.services.container import Services
from gridwright.voice.agent import SYSTEM_PROMPT
from gridwright.voice.context import parse_context
from gridwright.voice.models import VoiceDecision
from gridwright.voice.runtime import view_only
from gridwright.voice.tools import TOOLS
from tests.unit.test_voice_agent import runtime_for

SET_NAME = os.environ.get("GRIDWRIGHT_EVAL_VOICE_SET", "control")
LIVE = os.environ.get("GRIDWRIGHT_EVAL_VOICE_LIVE") == "1"
AUDIO_DIR = os.environ.get("GRIDWRIGHT_EVAL_VOICE_AUDIO")
PACE_S = 3.6  # per request: under OpenRouter's 20 a minute for free models


def load(name: str) -> dict[str, Any]:
    text = Path(__file__).with_name(f"voice_{name}_set.json").read_text(encoding="utf-8")
    return dict(json.loads(text))


class Recording:
    """The gateway, counting its calls and keeping each reply's raw tool calls for the report."""

    def __init__(self, gateway: LLMGateway) -> None:
        self.gateway = gateway
        self.calls: list[Any] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.gateway, name)

    async def chat(self, *args: Any, **kwargs: Any) -> Any:
        reply = await self.gateway.chat(*args, **kwargs)
        self.calls.append([kwargs.get("role"), [[c.name, c.arguments] for c in reply.tool_calls]])
        return reply


def matches(decision: VoiceDecision | None, item: dict[str, Any]) -> bool:
    def one(expected: dict[str, Any]) -> bool:
        assert decision is not None
        if decision.kind != expected.get("kind", "ui"):
            return False
        if "actions" in expected and decision.actions != expected["actions"]:
            return False
        return not (expected.get("say_contains") and expected["say_contains"] not in (decision.say or ""))

    return decision is not None and any(one(e) for e in item["expect"])


def done(decision: VoiceDecision | None) -> Any:
    return None if decision is None else decision.actions or decision.say or decision.chat_text


def test_the_holdout_set_is_not_in_the_prompt() -> None:
    def plain(text: str) -> str:
        return re.sub(r"[^a-z0-9 ]", "", text.lower())

    shown = plain(SYSTEM_PROMPT + json.dumps(TOOLS))
    assert [i["said"] for i in load("holdout")["items"] if plain(i["said"]) in shown] == []


@pytest.mark.skipif(not LIVE, reason="live voice-model eval: set GRIDWRIGHT_EVAL_VOICE_LIVE=1")
async def test_voice_agent_command_set(services: Services) -> None:
    data, real = load(SET_NAME), Settings()  # the real configuration (backend/.env)
    gateway = LLMGateway(real)
    await gateway.capabilities.refresh_if_stale()
    recording = Recording(gateway)
    rt = runtime_for(services, recording, mode=real.voice_agent)
    rows: list[dict[str, Any]] = []
    for index, item in enumerate(data["items"]):
        screen = {**data["screen"], **item.get("screen", {})}
        wav = Path(AUDIO_DIR, f"item_{index:02d}.wav") if AUDIO_DIR else None
        heard = item["said"]
        recording.calls = []
        first: VoiceDecision | None = None
        early_ms = None
        if wav is not None:
            txt = wav.with_suffix(".txt")
            heard = txt.read_text(encoding="utf-8").strip() if txt.is_file() else heard
            started = time.perf_counter()
            task = rt.start_agent(wav.read_bytes(), parse_context(screen), None)
            first = (await task).decision if task is not None else None
            early_ms = round((time.perf_counter() - started) * 1000)
        applied = first if first is not None and view_only(first, parse_context(screen)) else None
        started = time.perf_counter()
        decision = await rt.decide(heard, screen, applied=applied)
        read_ms = round((time.perf_counter() - started) * 1000)
        corrected = applied is not None and not decision.applied
        ok = matches(decision, item) and not (corrected and not matches(applied, item))
        rows.append(
            {
                "said": item["said"],
                "heard": heard,
                "ok": ok,
                "corrected": corrected and matches(decision, item) and not ok,
                "early": applied is not None,
                "early_ok": matches(applied, item) if applied is not None else None,
                "unwanted_chat": decision.kind == "chat"
                and not any(e.get("kind") == "chat" for e in item["expect"]),
                "tier": decision.tier,
                "kind": decision.kind,
                "done": done(decision),
                "early_done": done(first),
                "early_ms": early_ms,
                "read_ms": read_ms,
                "calls": recording.calls,
            }
        )
        await asyncio.sleep(PACE_S * max(1, len(recording.calls)))
    await gateway.close()
    early = [r for r in rows if r["early"]]
    read = sorted(r["read_ms"] for r in rows if any(role == "voice_text" for role, _ in r["calls"]))
    report = {
        "set": SET_NAME,
        "mode": real.voice_agent,
        "items": len(rows),
        "exact": round(sum(r["ok"] for r in rows) / len(rows), 3),
        "corrected": sum(r["corrected"] for r in rows),
        "early": len(early),
        "early_ok": sum(r["early_ok"] for r in early),
        "by_catalogue": sum(1 for r in rows if r["tier"] == 1),
        "unwanted_chat_turns": sum(r["unwanted_chat"] for r in rows),
        "fallbacks": sum(1 for r in rows if r["tier"] == 3),
        "early_p50_ms": statistics.median(r["early_ms"] for r in early) if early else None,
        "read_p50_ms": statistics.median(read) if read else None,
        "read_p95_ms": read[int(0.95 * (len(read) - 1))] if read else None,
        "requests": sum(len(r["calls"]) for r in rows),
        "rows": rows,
    }
    out = BACKEND_DIR / "var" / "voice-eval.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    print({k: v for k, v in report.items() if k != "rows"})
    if SET_NAME == "control":
        assert report["exact"] >= 0.95
