"""The voice agent (docs/voice-agent.md, V4.2): a model that hears the utterance and decides what it means.

One model call per utterance (role ``voice``): the system prompt, the tools (:mod:`gridwright.voice.tools`), and a
user message with the screen, the recent turns, Whisper's text when it is already there, and the utterance audio
for a model that takes audio. The reply's tool calls are checked and carried out by :class:`ToolBox`; the result is
an ordinary :class:`VoiceDecision` with ``tier=4``, so the browser applies it as any other decision:

* UI tools only: ``kind="ui"`` with the actions and their confirmation as ``say``;
* ``plan_network``: ``kind="chat"`` with the rewritten request as ``chat_text``, after any UI actions;
* an answer, a question (from the model or from an ambiguous target) or a problem: ``kind="none"`` with ``say``.

The agent never decides an approval: "confirm", "reject" and the other control words stay with the catalogue
(:mod:`gridwright.voice.runtime` checks them first). Any failure (timeout, free allowance used up, refused audio,
nothing usable) returns no decision and a reason, and the caller falls back to the catalogue.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from gridwright.core.errors import DependencyUnavailableError
from gridwright.core.logging import get_logger
from gridwright.llm.allowance import FreeAllowanceError
from gridwright.llm.gateway import LLMClient, LLMResponse, Role, ToolCall
from gridwright.voice.context import ScreenContext
from gridwright.voice.models import VoiceDecision
from gridwright.voice.slots import FeederIndex, SlotEnv
from gridwright.voice.tools import TOOL_NAMES, TOOLS, Elements, Plan, ToolBox

log = get_logger(__name__)
PROMPT_VERSION = "2026-12-26.2"
SYSTEM_PROMPT = """You turn what the user says into tool calls for Gridwright, a power-network planning app.

1. First decide: is it about the SCREEN (views, zoom, panels, selecting or looking at something, showing results) or
   about the NETWORK (anything that adds, changes, deletes, connects, checks or calculates, or asks about the network)?
   Network requests are one plan_network call, even when they name an element: do not select it first.
2. A sentence with two requests ("... and ...") needs two calls, in the order said. Do both.
3. Do only what was said. Do not add a view, a zoom or a selection nobody asked for.
4. Copy names, ids and numbers as said. Do not replace them with what is on the screen, and do not invent ids.
5. "It", "its", "this one" mean the selected element: target {"which": "selected"}. Any other element is described by
   what was said, without "which".
6. A bare yes, no, okay, stop, cancel or thanks, or noise, is not a request: call nothing(). The app handles approvals.
7. Always answer with tool calls, not with text. Keep texts short.

Examples:
- "close the chat and zoom in" -> close_panel(panel="chat"); zoom(step="in")
- "switch to the schematic and fit it" -> set_view(view="schematic"); zoom(step="fit")
- "open the findings and pull back" -> open_panel(panel="findings"); zoom(step="out")
- "make it 150 percent" -> zoom(percent=150)
- "open the schematic of hilltop 310" -> show_feeder(feeder="hilltop 310", view="schematic")
- "select the 630 kVA transformer" -> select(target={"kind": "transformer", "rating_kva": 630})
- "mark every transformer" -> select(target={"kind": "transformer", "all": true})
- "take me to the breaker" -> zoom_to(target={"kind": "breaker"})
- "get closer to this one" -> zoom_to(target={"which": "selected"})
- "I want to see the details of TR 7" -> show_properties(target={"id": "TR-7"})
- "select the breaker and show me its details" -> select(target={"kind": "breaker"}); show_properties(target={"which": "selected"})
- "colour the map by loading" -> show_overlay(overlay="loading")
- "which feeder am I looking at" -> answer(text="<the feeder on screen>")
- "change the rating of TR 7 to 1000 kVA" -> plan_network(request="Change the rating of transformer TR-7 to 1000 kVA on feeder <on screen>")
- "how much solar can this feeder take" -> plan_network(request="How much solar can feeder <on screen> take?")"""
MAX_TOKENS = 512


@dataclass
class Utterance:
    """One utterance as the agent gets it: Whisper's text (None while it is still being transcribed) and/or the
    audio (a WAV file), with the screen it was said on."""

    screen: ScreenContext
    text: str | None = None
    audio: bytes | None = None


@dataclass
class Outcome:
    decision: VoiceDecision | None
    reason: str = ""  # why there is no decision (logged; "allowance" is told to the user)
    ms: float = 0.0


class TurnMemory:
    """The last few voice turns of one stream or thread: what was heard and what was done ("Recent")."""

    def __init__(self, size: int = 4) -> None:
        self.turns: deque[dict[str, str]] = deque(maxlen=max(0, size))

    def add(self, heard: str, decision: VoiceDecision) -> None:
        if not self.turns.maxlen or not heard.strip():
            return
        did = decision.say or decision.chat_text or decision.kind
        if decision.kind == "chat" and decision.chat_text:
            did = f"sent to the planner: {decision.chat_text}"
        elif decision.kind == "none" and decision.say and decision.say.endswith("?"):
            did = f"asked: {decision.say}"
        self.turns.append({"heard": heard.strip()[:200], "did": str(did)[:200]})

    def prompt(self) -> list[dict[str, str]]:
        return list(self.turns)


class VoiceAgent:
    def __init__(
        self,
        llm: LLMClient,
        feeders: Callable[[], FeederIndex],
        elements: Elements,
        *,
        timeout_s: float = 8.0,
        hedge_s: float = 3.0,
    ) -> None:
        self.llm = llm
        self._feeders = feeders
        self._elements = elements
        self.timeout_s = timeout_s
        self.hedge_s = hedge_s

    async def _ask(self, messages: list[dict[str, Any]], role: Role) -> LLMResponse:
        """The voice model's answer, hedged: when the first request has not answered after ``hedge_s``, the same
        request is sent again and the first answer wins (free endpoints stall now and then for many seconds while
        most answers take about a second). Raises ``TimeoutError`` after ``timeout_s``, or the last call's error."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout_s

        def start() -> asyncio.Task[LLMResponse]:
            return asyncio.ensure_future(
                self.llm.chat(messages, tools=TOOLS, role=role, temperature=0.0, max_tokens=MAX_TOKENS)
            )

        tasks = [start()]
        error: BaseException | None = None
        try:
            if 0 < self.hedge_s < self.timeout_s:
                done, _ = await asyncio.wait(tasks, timeout=self.hedge_s)
                if not done:
                    log.info("voice agent: no answer yet, asking again", after_s=self.hedge_s)
                    tasks.append(start())
            while tasks:
                remaining = deadline - loop.time()
                done, _ = await asyncio.wait(
                    tasks, timeout=max(0.0, remaining), return_when=asyncio.FIRST_COMPLETED
                )
                if not done:
                    raise TimeoutError
                for task in done:
                    tasks.remove(task)
                    if task.exception() is None:
                        return task.result()
                    error = task.exception()
            assert error is not None
            raise error
        finally:
            for task in tasks:
                task.cancel()

    def messages(self, utterance: Utterance, memory: TurnMemory | None) -> list[dict[str, Any]]:
        lines = [utterance.screen.summary() or "Screen: {}"]
        recent = memory.prompt() if memory else []
        if recent:
            lines.append("Recent: " + json.dumps(recent, ensure_ascii=False))
        if utterance.text:
            lines.append(f'Heard (speech-to-text, may have errors): "{utterance.text.strip()}"')
        content: list[dict[str, Any]] = [{"type": "text", "text": "\n".join(lines)}]
        if utterance.audio:
            data = base64.b64encode(utterance.audio).decode("ascii")
            content.append({"type": "input_audio", "input_audio": {"data": data, "format": "wav"}})
        return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}]

    async def decide(self, utterance: Utterance, memory: TurnMemory | None = None) -> Outcome:
        """One model call and its checked tool calls; no decision (with a reason) when anything fails."""
        if not (utterance.audio or (utterance.text and utterance.text.strip())):
            return Outcome(None, "nothing heard")
        started = time.perf_counter()

        def took() -> float:
            return round((time.perf_counter() - started) * 1000, 1)

        try:
            # the model that hears for the audio, the one that reads best for a transcript
            role: Role = "voice" if utterance.audio else "voice_text"
            response = await self._ask(self.messages(utterance, memory), role)
        except TimeoutError:
            log.warning("voice agent timed out", seconds=self.timeout_s)
            return Outcome(None, "timeout", took())
        except FreeAllowanceError as exc:
            log.warning("voice agent: free allowance used up", error=exc.message[:200])
            return Outcome(None, "allowance", took())
        except DependencyUnavailableError as exc:
            log.warning("voice agent call failed", audio=bool(utterance.audio), error=exc.message[:300])
            return Outcome(None, "llm_failed", took())
        box = ToolBox(
            SlotEnv(utterance.screen, self._feeders()),
            self._elements,
            heard=utterance.text,
        )
        tool_calls = response.tool_calls or text_calls(response.content)
        plan = await box.run(tool_calls)
        if not tool_calls and response.content.strip():
            plan.answer = response.content.strip()[:600]  # a model that answered in words instead of a tool
        decision = to_decision(plan, utterance.text or "")
        log.info(
            "voice agent",
            tools=plan.tools,
            kind=decision.kind if decision else None,
            actions=len(plan.actions),
            problems=len(plan.problems),
            audio=bool(utterance.audio),
            ms=took(),
            prompt_version=PROMPT_VERSION,
        )
        return Outcome(decision, "" if decision else "nothing usable", took())


_TEXT_CALL = re.compile(r"^\s*([a-z_]+)\s*\((.*)\)\s*[.;]?\s*$", re.S)
_TEXT_ARG = re.compile(r"([a-z_]+)\s*=\s*(\"(?:[^\"\\]|\\.)*\"|'[^']*'|[^,()]+)")


def text_calls(content: str) -> list[ToolCall]:
    """Tool calls a model wrote as text instead of calling them ("ask_user(question=\"Which one?\")"), one per
    line; only the agent's own tools with simple ``key=value`` arguments. Anything else stays text."""
    found: list[ToolCall] = []
    for i, line in enumerate(p for p in re.split(r"\n|(?<=\))\s*[;,]\s*(?=[a-z_]+\()", content) if p.strip()):
        match = _TEXT_CALL.match(line)
        if match is None or match.group(1) not in TOOL_NAMES:
            return []
        args: dict[str, Any] = {}
        for key, raw in _TEXT_ARG.findall(match.group(2)):
            value = raw.strip()
            if value[:1] in "\"'" and value[-1:] == value[:1]:
                args[key] = value[1:-1].replace('\\"', '"')
            else:
                try:
                    args[key] = json.loads(value)
                except ValueError:
                    args[key] = value
        found.append(ToolCall(f"text_{i}", match.group(1), args, json.dumps(args)))
    return found


def to_decision(plan: Plan, heard: str) -> VoiceDecision | None:
    """The plan as a decision the browser applies (``tier=4``); None when the reply held nothing usable."""
    if plan.empty:  # "nothing" was called: not a request; else the reply held nothing usable
        return VoiceDecision(kind="none", tier=4, text=heard, normalised=heard) if plan.no_request else None
    base: dict[str, Any] = {"tier": 4, "text": heard, "normalised": heard, "command_id": None}
    if plan.question:  # an ambiguous element or an unclear request: ask before doing half of it
        return VoiceDecision(kind="none", say=plan.question, **base)
    confirmation = " · ".join(plan.says) or None
    if plan.chat_text:
        return VoiceDecision(
            kind="chat", chat_text=plan.chat_text, actions=plan.actions, say=confirmation, model=None, **base
        )
    if plan.actions:
        say = plan.answer or confirmation
        if plan.problems:
            say = " · ".join([*filter(None, [say]), *plan.problems])
        return VoiceDecision(kind="ui", actions=plan.actions, say=say, **base)
    return VoiceDecision(kind="none", say=plan.answer or " · ".join(plan.problems), **base)


def describe(decision: VoiceDecision) -> str:
    """A short log line of what a decision does."""
    if decision.kind == "ui":
        return ", ".join(str(a.get("type")) for a in decision.actions)
    return decision.chat_text or decision.say or decision.kind
