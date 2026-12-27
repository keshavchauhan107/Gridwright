"""The voice agent (docs/voice-agent.md): a model that hears the utterance and decides what it means.

One model call per utterance (role ``voice``): the system prompt, the tools (:mod:`gridwright.voice.tools`), and a
user message with the screen, the recent turns, what was drawn last and what the app asked, Whisper's text when it is
already there, and the utterance audio for a model that takes audio. The reply's tool calls are checked and carried out
by :class:`~gridwright.voice.toolbox.ToolBox`; the result is an ordinary :class:`VoiceDecision` with ``tier=4``, so the
browser applies it as any other decision:

* view changes and edits of the network: ``kind="ui"`` with the actions and their confirmation as ``say``;
* ``plan_network``: ``kind="chat"`` with the rewritten request as ``chat_text``, after any actions;
* an answer, a question or a problem alone: ``kind="none"`` with ``say``.

Nothing is stored here. The edits of a reply are a draft in the :class:`Outcome`: the runtime applies it before the
decision goes out, or reads it back first when it needs a "yes".

The agent never decides an approval: "yes", "no", "confirm" and the other control words are read by code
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
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from gridwright.core.errors import DependencyUnavailableError
from gridwright.core.logging import get_logger
from gridwright.llm.allowance import FreeAllowanceError
from gridwright.llm.gateway import LLMClient, LLMResponse, Role, ToolCall
from gridwright.voice.context import ScreenContext
from gridwright.voice.drawing.draft import Draft
from gridwright.voice.drawing.state import DrawState, Pending, Waiting
from gridwright.voice.drawing.wording import lacks_a_step
from gridwright.voice.early import heard_otherwise, ran_together
from gridwright.voice.models import DecisionKind, VoiceDecision
from gridwright.voice.slots import FeederIndex, SlotEnv
from gridwright.voice.toolbox import Elements, NewDraft, Plan, ToolBox, Undo
from gridwright.voice.tools import DRAW_TOOL_NAMES, TOOL_NAMES, TOOLS

log = get_logger(__name__)
PROMPT_VERSION = "2026-12-26.5"
SYSTEM_PROMPT = """You turn what the user says into tool calls for Gridwright, a power-network planning app.

1. First decide what the words are about:
   - the SCREEN: views, zoom, panels, selecting or looking at something, showing results -> the view tools;
   - DRAWING: add, put, connect, change, rename, open or close switchgear, delete, undo -> add, connect, change,
     set_state, remove, undo. They work on the feeder on screen, at once;
   - PLANNING: run a study, check, calculate, "what if", design a whole feeder, or a question about the network
     -> one plan_network call.
2. A sentence with several requests ("..., then ... and ...") needs one call for each, in the order said. Do them all.
3. Do only what was said. Do not add a view, a zoom, a selection or equipment nobody asked for. Leave out what was not
   said: the app goes on from what was drawn last, picks the equipment, and asks the user when it needs to know more.
4. Copy names, ids, numbers and units as said. Do not replace them with what is on the screen, and do not invent ids.
5. "It", "its", "this one" mean the selected element: target {"which": "selected"}. Any other element is described by
   what was said, without "which".
6. "Drawing" tells what was drawn last, and what the app has just asked. When the words answer that question, make the
   call it is about again, with the answer filled in.
7. A bare yes, no, okay, stop, cancel or thanks, or noise, is not a request: call nothing(). The app handles approvals.
8. Always answer with tool calls, not with text. Keep texts short.

Examples:
- "close the chat and zoom in" -> close_panel(panel="chat"); zoom(step="in")
- "switch to the schematic and fit it" -> set_view(view="schematic"); zoom(step="fit")
- "open the findings and pull back" -> open_panel(panel="findings"); zoom(step="out")
- "make it 150 percent" -> zoom(percent=150)
- "open the schematic of hilltop 310" -> show_feeder(feeder="hilltop 310", view="schematic")
- "select the 630 kVA transformer" -> select(target={"kind": "transformer", "rating_kva": 630})
- "mark every transformer" -> select(target={"kind": "transformer", "all": true})
- "select the new lines" -> select(target={"kind": "line", "all": true})
- "take me to the breaker" -> zoom_to(target={"kind": "breaker"})
- "get closer to this one" -> zoom_to(target={"which": "selected"})
- "I want to see the details of TR 7" -> show_properties(target={"id": "TR-7"})
- "select the breaker and show me its details" -> select(target={"kind": "breaker"}); show_properties(target={"which": "selected"})
- "colour the map by loading" -> show_overlay(overlay="loading")
- "which feeder am I looking at" -> answer(text="<the feeder on screen>")
- "add a 100 kVA transformer at the end of S3" -> add(kind="transformer", rating="100 kVA", at={"id": "S3"})
- "draw a vertical busbar, then two lines" -> add(kind="busbar", orientation="vertical"); add(kind="line", count=2)
- "a load of 40 kVA on each transformer" -> add(kind="load", rating="40 kVA", at={"kind": "transformer", "all": true}, each=true)
- "put a fuse before TR 7" -> add(kind="fuse", at={"id": "TR-7"})
- "change the rating of TR 7 to 1000 kVA" -> change(target={"id": "TR-7"}, property="rating", value="1000 kVA")
- "make it 250 kVA" -> change(target={"which": "selected"}, property="rating", value="250 kVA")
- "call it Market" -> change(target={"which": "selected"}, property="name", value="Market")
- "open the switch" -> set_state(target={"kind": "switch"}, state="open")
- "remove the second one" -> remove(target={"ordinal": 2})
- "undo the last two steps" -> undo(steps=2)
- "run a short circuit study" -> plan_network(request="Run a short circuit study on feeder <on screen>")
- "what if I add a 500 kW solar plant at S3" -> plan_network(request="What if a 500 kW solar plant is added at S3 on feeder <on screen>?")"""
MAX_TOKENS = 800
REQUESTS_MAX = 3  # the same question to the model, while no answer comes
LACKS_A_STEP = "Your answer was only {}. The sentence asks for more: answer again, with a call for every part of it, in order."
HEARD_OTHERWISE = """Another model listened to the audio itself and understood: {}.
Speech-to-text runs numbers together ("450 kVA loads" for "four 50 kVA loads"), writes "to" as a dash and misspells names; the
other model may mistake what is to be done. Decide what was really said, and answer again."""
SECOND_S = 2.0  # with less time than this left there is no second answer
LISTENED_S = 1.0  # how long an edit waits for what the model that listens understood
WAITS = "waits for the transcript"  # Outcome.reason: an edit, but only the audio or an unsure transcript was heard


@dataclass
class Utterance:
    """One utterance as the agent gets it: Whisper's text (None while it is still being transcribed) and/or the
    audio (a WAV file), with the screen it was said on. ``listened``: the answer on the audio, for one with a text."""

    screen: ScreenContext
    text: str | None = None
    audio: bytes | None = None
    listened: asyncio.Task[Outcome] | None = None


@dataclass(frozen=True)
class Question:
    """An utterance as it is put to the model, and until when (``time.perf_counter()``) an answer is waited for."""

    messages: list[dict[str, Any]]
    until: float

    def left_s(self) -> float:
        return self.until - time.perf_counter()


@dataclass(frozen=True)
class Desk:
    """What an utterance draws on: what was drawn and asked so far, and how the feeder is changed. Without ``new_draft``
    and ``undo`` nothing may be changed on what was heard so far, and an edit waits (:data:`WAITS`)."""

    state: DrawState
    new_draft: NewDraft | None = None
    undo: Undo | None = None


@dataclass
class Outcome:
    """What became of one utterance."""

    decision: (
        VoiceDecision | None
    )  # what the browser does; None: the catalogue decides, or the transcript is needed
    reason: str = ""  # why there is no decision (logged; "allowance" is told to the user)
    ms: float = 0.0
    feeder: str | None = None  # the feeder on screen once the decision is carried out
    draft: Draft | None = None  # the edits to apply before the decision goes out
    pending: Pending | None = None  # what needs a "yes" first: the decision then only asks for it
    waiting: Waiting | None = None  # the call that goes on once the decision's question is answered
    answered: bool = False  # the words answered the app's open question
    calls: Sequence[ToolCall] = ()  # what the model answered
    stuck: bool = False  # something of it could not be done: "There is no TR-72 on this feeder"

    @property
    def waits(self) -> bool:
        return self.reason == WAITS


class TurnMemory:
    """The last few voice turns of one browser tab: what was heard and what was done ("Recent")."""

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
        timeout_s: float = 12.0,
        hedge_s: float = 3.0,
    ) -> None:
        self.llm = llm
        self._feeders = feeders
        self._elements = elements
        self.timeout_s = timeout_s
        self.hedge_s = hedge_s

    async def _ask(
        self, messages: list[dict[str, Any]], role: Role, timeout_s: float | None = None
    ) -> LLMResponse:
        """The voice model's answer, hedged: whenever none has come for ``hedge_s``, the request is sent again
        (:data:`REQUESTS_MAX` in all) and the first answer wins (free endpoints stall now and then for many seconds
        while most answers take about a second). Raises ``TimeoutError`` after ``timeout_s``, or the last call's error."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (self.timeout_s if timeout_s is None else timeout_s)

        def start(role: Role) -> asyncio.Task[LLMResponse]:
            return asyncio.ensure_future(
                self.llm.chat(messages, tools=TOOLS, role=role, temperature=0.0, max_tokens=MAX_TOKENS)
            )

        tasks, sent = [start(role)], 1
        error: BaseException | None = None
        try:
            while tasks:
                now = loop.time()
                hedge = self.hedge_s > 0 and sent < REQUESTS_MAX and now + self.hedge_s < deadline
                wait = self.hedge_s if hedge else max(0.0, deadline - now)
                done, _ = await asyncio.wait(tasks, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    if not hedge:
                        raise TimeoutError
                    log.info("voice agent: no answer yet, asking again", sent=sent)
                    # a stalled endpoint often stalls again: the second one goes to the model that hears, which reads too
                    tasks.append(start("voice" if sent == 1 else role))
                    sent += 1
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

    async def _all_steps(self, calls: list[ToolCall], question: Question, heard: str) -> list[ToolCall]:
        """The calls of a second answer when the first one lacks a step of the sentence; the first ones when the second has
        no more of them, or does not come."""
        if not lacks_a_step(calls, heard):
            return calls
        again = await self._again(question, LACKS_A_STEP.format(", ".join(c.name for c in calls)))
        log.info("voice agent: asked again for a missing step", first=len(calls), then=len(again))
        return again if len(again) > len(calls) else calls

    async def _both_heard(
        self, calls: list[ToolCall], question: Question, utterance: Utterance, *, stuck: bool = False
    ) -> list[ToolCall]:
        """The first answer's calls held against those of the model that listened to the audio: the latter when the transcript
        ran two numbers together; those of a second answer, given both, when it caught a number or a name that neither the
        transcript nor the first answer has, or the first answer was ``stuck``; else the first ones."""
        listened, heard = utterance.listened, utterance.text or ""
        if listened is None:
            return calls
        if stuck or any(c.name in DRAW_TOOL_NAMES for c in calls):
            await asyncio.wait({listened}, timeout=max(0.0, min(LISTENED_S, question.left_s() - SECOND_S)))
        if not listened.done() or listened.cancelled() or listened.exception() is not None:
            return calls
        theirs, shown = listened.result().calls, question.messages[-1]["content"][0]["text"]
        if not theirs or written(theirs) == written(calls):
            return calls
        if ran_together(calls, theirs, heard):
            log.info("voice agent: numbers run together in the transcript")
            return list(theirs)
        if not stuck and not heard_otherwise(theirs, f"{heard} {written(calls)}", shown):
            return calls
        again = await self._again(question, HEARD_OTHERWISE.format(written(theirs)))
        log.info("voice agent: asked again with both readings", stuck=stuck, then=len(again))
        return again or calls

    async def _again(self, question: Question, note: str) -> list[ToolCall]:
        """The calls of a second answer to the same question with a note; none when there is no time for it."""
        if question.left_s() < SECOND_S:
            return []
        system, user = question.messages
        content = [*user["content"], {"type": "text", "text": note}]
        try:
            reply = await self._ask([system, {**user, "content": content}], "voice_text", question.left_s())
        except (TimeoutError, DependencyUnavailableError):
            return []
        return reply.tool_calls

    def _no_answer(self, exc: Exception, *, audio: bool) -> str:
        """Why the model gave no answer (:attr:`Outcome.reason`)."""
        if isinstance(exc, FreeAllowanceError):
            log.warning("voice agent: free allowance used up", error=exc.message[:200])
            return "allowance"
        if isinstance(exc, DependencyUnavailableError):
            log.warning("voice agent call failed", audio=audio, error=exc.message[:300])
            return "llm_failed"
        log.warning("voice agent timed out", seconds=self.timeout_s)
        return "timeout"

    def messages(
        self, utterance: Utterance, memory: TurnMemory | None, state: DrawState | None = None
    ) -> list[dict[str, Any]]:
        lines = [utterance.screen.summary() or "Screen: {}"]
        recent = memory.prompt() if memory else []
        if recent:
            lines.append("Recent: " + json.dumps(recent, ensure_ascii=False))
        if state is not None and (drawing := state.prompt()):
            lines.append("Drawing: " + json.dumps(drawing, ensure_ascii=False))
        if utterance.text:
            lines.append(f'Heard (speech-to-text, may have errors): "{utterance.text.strip()}"')
        content: list[dict[str, Any]] = [{"type": "text", "text": "\n".join(lines)}]
        if utterance.audio:
            data = base64.b64encode(utterance.audio).decode("ascii")
            content.append({"type": "input_audio", "input_audio": {"data": data, "format": "wav"}})
        return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}]

    async def decide(
        self, utterance: Utterance, memory: TurnMemory | None = None, desk: Desk | None = None
    ) -> Outcome:
        """One model call (another one when the answer lacks something: :meth:`_both_heard`, :meth:`_all_steps`) and its
        checked tool calls; no decision (with a reason) when anything fails."""
        if not (utterance.audio or (utterance.text and utterance.text.strip())):
            return Outcome(None, "nothing heard")
        started = time.perf_counter()

        def took() -> float:
            return round((time.perf_counter() - started) * 1000, 1)

        state, heard = desk.state if desk else None, utterance.text
        question = Question(self.messages(utterance, memory, state), started + self.timeout_s)
        try:
            # the model that hears for the audio, the one that reads best for a transcript
            response = await self._ask(question.messages, "voice" if utterance.audio else "voice_text")
        except (TimeoutError, DependencyUnavailableError) as exc:
            return Outcome(None, self._no_answer(exc, audio=bool(utterance.audio)), took())
        calls = first = response.tool_calls or text_calls(response.content)
        if heard:
            calls = await self._both_heard(calls, question, utterance)
            calls = await self._all_steps(calls, question, heard)
        asked = state.waiting if state is not None and heard else None
        answered = asked is not None and answers(calls, asked)
        if asked is not None and answered:
            # it goes on with what was said after the call that lacked something
            calls, heard = [*calls, *asked.rest], f"{asked.heard}, {heard}"
        answer = "" if calls else response.content  # a model that answered in words instead of a tool
        outcome = await self.carry_out(calls, utterance.screen, heard, desk, answer=answer)
        undid = any(c.name == "undo" for c in calls)  # the one thing that is done by now
        if outcome.stuck and calls is first and not undid:
            calls = await self._both_heard(first, question, utterance, stuck=True)
            if calls is not first:
                outcome = await self.carry_out(calls, utterance.screen, heard, desk)
        outcome.ms, outcome.answered, outcome.calls = took(), answered, calls
        return outcome

    async def carry_out(
        self,
        calls: Sequence[ToolCall],
        screen: ScreenContext,
        heard: str | None,
        desk: Desk | None = None,
        *,
        answer: str = "",
    ) -> Outcome:
        """Check the calls and carry them out: the view changes as actions, the edits on a draft."""
        box = ToolBox(
            SlotEnv(screen, self._feeders()),
            self._elements,
            heard=heard,
            drawn=desk.state.refs() if desk else None,
            new_draft=desk.new_draft if desk else None,
            undo=desk.undo if desk else None,
        )
        plan = await box.run(calls)
        if answer.strip():
            plan.answer = answer.strip()[:600]
        outcome = settle(plan, heard or "")
        outcome.feeder = box.screen.active_feeder
        log.info(
            "voice agent",
            tools=plan.tools,
            kind=outcome.decision.kind if outcome.decision else None,
            actions=len(plan.actions),
            problems=len(plan.problems),
            asks=plan.asks if plan.question else None,
            reason=outcome.reason or None,
            audio=heard is None,
            prompt_version=PROMPT_VERSION,
        )
        return outcome


def answers(calls: Sequence[ToolCall], asked: Waiting) -> bool:
    """Whether the model's one call is the one the app asked about, completed."""
    if len(calls) != 1 or calls[0].name != asked.call.name:
        return False
    return bool(calls[0].arguments.get("kind") == asked.call.arguments.get("kind"))


def written(calls: Sequence[ToolCall]) -> str:
    """Calls as the prompt's examples write them."""
    return "; ".join(
        f"{c.name}({', '.join(f'{k}={json.dumps(v, ensure_ascii=False)}' for k, v in c.arguments.items())})"
        for c in calls
    )


_TEXT_CALL = re.compile(r"^\s*([a-z_]+)\s*\((.*)\)\s*[.;]?\s*$", re.S)
_TEXT_ARG = re.compile(r"([a-z_]+)\s*=\s*(\"(?:[^\"\\]|\\.)*\"|'[^']*'|\{.*?\}(?=\s*(?:,|$))|[^,()]+)")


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


def settle(plan: Plan, heard: str) -> Outcome:
    """What a plan amounts to: a decision with the edits to apply for it, or first the question whether to."""
    if plan.waits:
        return Outcome(None, WAITS)
    draft, stuck = plan.draft, bool(plan.problems)
    if draft is not None and (question := draft.question):
        # What was said before the edits is done now; the edits and what comes after them wait for the "yes".
        actions, says = plan.edits_from
        now = replace(
            plan, actions=plan.actions[:actions], says=plan.says[:says], chat_text=None, answer=None, problems=[],
            question=question, asks="confirm",
        )  # fmt: skip
        then = replace(plan, actions=plan.actions[actions:], says=plan.says[says:])
        pending = Pending(question, draft, to_decision(then, heard), plan.waiting)
        return Outcome(to_decision(now, heard), pending=pending, stuck=stuck)
    decision = to_decision(plan, heard)
    if decision is None:
        return Outcome(None, "nothing usable")
    return Outcome(decision, draft=draft, pending=plan.pending, waiting=plan.waiting, stuck=stuck)


def to_decision(plan: Plan, heard: str) -> VoiceDecision | None:
    """The plan as a decision the browser applies (``tier=4``); None when the reply held nothing usable."""
    if plan.empty:  # "nothing" was called: not a request; else the reply held nothing usable
        return VoiceDecision(kind="none", tier=4, text=heard, normalised=heard) if plan.no_request else None
    kind: DecisionKind = "chat" if plan.chat_text else "ui" if plan.actions else "none"
    said = [*plan.says, plan.answer, *plan.problems, plan.question]
    return VoiceDecision(
        kind=kind,
        tier=4,
        text=heard,
        normalised=heard,
        actions=plan.actions,
        chat_text=plan.chat_text,
        say=" · ".join(s for s in said if s) or None,
        ask=plan.asks if plan.question else None,
    )
