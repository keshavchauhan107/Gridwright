"""The voice agent (docs/voice-agent.md): a model that hears the utterance and decides what it means.

One model call per utterance (role ``voice`` for the audio, ``voice_text`` for its transcript): the system prompt, the tools
(:mod:`gridwright.voice.tools`), and a user message with the screen, the recent turns, what was drawn last and what the app
asked (:mod:`gridwright.voice.prompt`). The reply's tool calls are checked and carried out by
:class:`~gridwright.voice.toolbox.ToolBox`; the result is an ordinary :class:`VoiceDecision` with ``tier=4``, so the browser
applies it as any other decision:

* view changes and edits of the network: ``kind="ui"`` with the actions and their confirmation as ``say``;
* ``plan_network``: ``kind="chat"`` with the rewritten request as ``chat_text``, after any actions;
* an answer, a question or a problem alone: ``kind="none"`` with ``say``.

A reply that looks something up ("zoom to the biggest transformer") is followed by another one that has the facts, up to
``max_steps`` of them. One that asks for a picture, of the screen or of what the user shows to the camera, ends there: the
browser carries out the decision and sends the picture, and :meth:`VoiceAgent.seen` goes on with it. An answer never has a
figure that the model was not given.

Nothing is stored here. The edits of a reply are a draft in the :class:`Outcome`: the runtime applies it before the
decision goes out, or reads it back first when it needs a "yes".

The agent never decides an approval: "yes", "no", "confirm" and the other control words are read by code
(:mod:`gridwright.voice.runtime` checks them first). Any failure (timeout, free allowance used up, refused audio,
nothing usable) returns no decision and a reason, and the caller falls back to the catalogue.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import uuid4

from gridwright.core.errors import DependencyUnavailableError
from gridwright.core.logging import get_logger
from gridwright.llm.allowance import FreeAllowanceError
from gridwright.llm.gateway import LLMClient, LLMResponse, Role, ToolCall
from gridwright.voice.context import ScreenContext
from gridwright.voice.drawing.draft import Draft
from gridwright.voice.drawing.state import DrawState, Pending, Waiting
from gridwright.voice.drawing.wording import lacks_a_step
from gridwright.voice.early import heard_otherwise, ran_together
from gridwright.voice.facts import Fact, all_told, invented, named
from gridwright.voice.models import DecisionKind, LookAt, VoiceDecision
from gridwright.voice.prompt import (
    HEARD_OTHERWISE,
    LACKS_A_STEP,
    LOOK_IT_UP,
    PROMPT_VERSION,
    Message,
    Result,
    asked,
    exchanged,
    noted,
    seen,
)
from gridwright.voice.selectors import Drawn, current
from gridwright.voice.slots import FeederIndex, SlotEnv
from gridwright.voice.toolbox import (
    NO_PICTURE,
    TEXT_MAX,
    Elements,
    FactsOf,
    NewDraft,
    Plan,
    ToolBox,
    Undo,
    shown,
)
from gridwright.voice.tools import (
    DRAW_TOOL_NAMES,
    DRAW_TOOLS,
    LOOK,
    LOOKUPS,
    TALK_TOOLS,
    TOOL_NAMES,
    TOOLS,
    VIEW_TOOLS,
    with_camera,
)

log = get_logger(__name__)
MAX_TOKENS = 800
REQUESTS_MAX = 3  # the same question to the model, while no answer comes
SECOND_S = 2.0  # with less time than this left there is no second answer
LISTENED_S = 1.0  # how long an edit waits for what the model that listens understood
WAITS = "waits for the transcript"  # Outcome.reason: an edit, but only the audio or an unsure transcript was heard
BLIND_S = 120.0  # no picture is asked for in this time after none could be read
_THIS = re.compile(r"\b(?:this|these|here)\b", re.I)
# How a model says that it does not know what is meant.
_CANNOT_TELL = re.compile(
    r"\b(?:can ?not|can't|unable|not (?:sure|able)|(?:don't|do not) (?:know|see|have)|select (?:it|the|an?|one)|"
    r"which (?:one|element|device))\b",
    re.I,
)
_ACTING = [*VIEW_TOOLS, *DRAW_TOOLS, *TALK_TOOLS]  # for the last reply: nothing more to look up
_AFTER_LOOK = [*VIEW_TOOLS, *TALK_TOOLS]  # nothing is changed on what a picture of the screen shows
_WITH_CAMERA = {  # whether pictures can be read -> the tools for a browser that has a camera
    True: with_camera([*TOOLS, LOOK]),
    False: with_camera(TOOLS),
}
_ACTING_WITH_CAMERA = with_camera(_ACTING)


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
    """An utterance as it is put to the model, with the tools for the answer, and until when (``time.perf_counter()``) one is
    waited for."""

    messages: list[Message]
    until: float
    tools: list[dict[str, Any]] = field(default_factory=lambda: TOOLS)

    def left_s(self) -> float:
        return self.until - time.perf_counter()

    @property
    def told(self) -> str:
        """The screen and the words, as the model was given them."""
        return str(self.messages[1]["content"][0]["text"])


@dataclass(frozen=True)
class Looking:
    """A picture the model has asked for, and the conversation that goes on once it is there."""

    heard: str
    question: str  # what the model wants to know of it
    messages: list[Message]  # up to the reply that asked for it
    results: list[Result]  # that reply; its last call is the one for the picture
    step: int
    source: LookAt = "screen"
    id: str = field(default_factory=lambda: uuid4().hex)


@dataclass(frozen=True)
class Desk:
    """What an utterance draws on: what was drawn and asked so far, and how the feeder is changed. Without ``new_draft``
    and ``undo`` nothing may be changed on what was heard so far: an edit waits (:data:`WAITS`), and so does what needs the
    camera. ``on_sight``: what is drawn comes from a picture of the camera, and the draft reads all of it back."""

    state: DrawState
    new_draft: NewDraft | None = None
    undo: Undo | None = None
    on_sight: bool = False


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
    about: tuple[str, ...] = ()  # the elements its answer names (refs): what "it" is after that
    looking: Looking | None = None  # the picture to send, before all of it can be decided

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
        facts: FactsOf | None = None,
        looks: Callable[[], bool] = lambda: False,
        substations: Callable[[], FeederIndex] = FeederIndex,
        timeout_s: float = 12.0,
        hedge_s: float = 3.0,
        max_steps: int = 3,
        look_timeout_s: float = 15.0,
    ) -> None:
        """``facts``: what is known of a feeder. ``looks``: whether there is a model for pictures. ``substations``: their
        names, for a drawing that is read in."""
        self.llm = llm
        self._feeders = feeders
        self._substations = substations
        self._elements = elements
        self._facts = facts
        self._looks = looks
        self.timeout_s = timeout_s
        self.hedge_s = hedge_s
        self.max_steps = max_steps
        self.look_timeout_s = look_timeout_s
        self._blind_until = 0.0

    async def _ask(self, question: Question, role: Role) -> LLMResponse:
        """The voice model's answer, hedged: whenever none has come for ``hedge_s``, the request is sent again
        (:data:`REQUESTS_MAX` in all) and the first answer wins (free endpoints stall now and then for many seconds
        while most answers take about a second); not with a picture, which takes longer. Raises ``TimeoutError`` when the time
        is up, or the last call's error."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + question.left_s()
        most = 1 if role == "voice_look" or self.hedge_s <= 0 else REQUESTS_MAX

        def start(role: Role) -> asyncio.Task[LLMResponse]:
            return asyncio.ensure_future(
                self.llm.chat(
                    question.messages, tools=question.tools, role=role, temperature=0.0, max_tokens=MAX_TOKENS
                )
            )

        tasks, sent = [start(role)], 1
        error: BaseException | None = None
        try:
            while tasks:
                now = loop.time()
                hedge = sent < most and now + self.hedge_s < deadline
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
        theirs = listened.result().calls
        if not theirs or written(theirs) == written(calls):
            return calls
        if ran_together(calls, theirs, heard):
            log.info("voice agent: numbers run together in the transcript")
            return list(theirs)
        if not stuck and not heard_otherwise(theirs, f"{heard} {written(calls)}", question.told):
            return calls
        again = await self._again(question, HEARD_OTHERWISE.format(written(theirs)))
        log.info("voice agent: asked again with both readings", stuck=stuck, then=len(again))
        return again or calls

    async def _again(self, question: Question, note: str) -> list[ToolCall]:
        """The calls of a second answer to the same question with a note; none when there is no time for it."""
        if question.left_s() < SECOND_S:
            return []
        try:
            reply = await self._ask(replace(question, messages=noted(question.messages, note)), "voice_text")
        except (TimeoutError, DependencyUnavailableError):
            return []
        return reply.tool_calls

    async def _not_made_up(
        self, calls: list[ToolCall], words: str, question: Question, heard: str
    ) -> tuple[list[ToolCall], str]:
        """The calls and the words of the answer. When it has a figure nobody gave the model ("There are 5 transformers"), the
        calls of a second answer, which looks it up; without one the question is the planner's."""
        said = words or _answer(calls)
        if not said or any(c.name in LOOKUPS for c in calls) or not invented(said, question.told):
            return calls, words
        again = await self._again(question, LOOK_IT_UP.format(said[:200]))
        log.info("voice agent: asked again for a figure it was not given", then=[c.name for c in again])
        if again and not invented(_answer(again), question.told):
            return again, ""
        others = [c for c in again or calls if c.name != "answer"]
        return [*others, ToolCall("planner", "plan_network", {"request": heard})], ""

    def _no_answer(self, exc: Exception, *, audio: bool = False) -> str:
        """Why the model gave no answer (:attr:`Outcome.reason`)."""
        if isinstance(exc, FreeAllowanceError):
            log.warning("voice agent: free allowance used up", error=exc.message[:200])
            return "allowance"
        if isinstance(exc, DependencyUnavailableError):
            log.warning("voice agent call failed", audio=audio, error=exc.message[:300])
            return "llm_failed"
        log.warning("voice agent timed out", seconds=self.timeout_s)
        return "timeout"

    async def _question(
        self, utterance: Utterance, memory: TurnMemory | None, state: DrawState | None, until: float
    ) -> Question:
        """The utterance as it is put to the model."""
        screen, looks, selected = utterance.screen, self._looks(), None
        # "what is this?", "make it twice as long": known at once. Not for the audio alone, on which nothing is answered.
        if utterance.text and self._facts is not None:
            refs = current(screen, state.refs() if state else Drawn())
            known = await self._facts(screen.active_feeder) if refs else None
            selected = known.about(refs) if known else None
        messages = asked(
            screen,
            heard=utterance.text,
            audio=utterance.audio,
            recent=memory.prompt() if memory else (),
            drawing=state.prompt() if state else None,
            selected=selected,
            looks=looks,
        )
        tools = _WITH_CAMERA[looks] if screen.camera else [*TOOLS, LOOK] if looks else TOOLS
        return Question(messages, until, tools)

    async def decide(
        self, utterance: Utterance, memory: TurnMemory | None = None, desk: Desk | None = None
    ) -> Outcome:
        """One model call and its checked tool calls; no decision (with a reason) when anything fails. Another call when the
        answer lacks something (:meth:`_both_heard`, :meth:`_all_steps`, :meth:`_not_made_up`) or looks something up."""
        if not (utterance.audio or (utterance.text and utterance.text.strip())):
            return Outcome(None, "nothing heard")
        started = time.perf_counter()

        def took() -> float:
            return round((time.perf_counter() - started) * 1000, 1)

        state, heard = desk.state if desk else None, utterance.text
        question = await self._question(utterance, memory, state, started + self.timeout_s)
        try:
            # the model that hears for the audio, the one that reads best for a transcript
            response = await self._ask(question, "voice" if utterance.audio else "voice_text")
        except (TimeoutError, DependencyUnavailableError) as exc:
            return Outcome(None, self._no_answer(exc, audio=bool(utterance.audio)), took())
        calls = first = response.tool_calls or text_calls(response.content)
        if heard:
            calls = await self._both_heard(calls, question, utterance)
            calls = await self._all_steps(calls, question, heard)
        words = "" if calls else response.content  # a model that answered in words instead of a tool
        if heard:
            calls, words = await self._not_made_up(calls, words, question, heard)
            if utterance.screen.camera == "on":
                calls, words = _look_at_it(calls, words, heard)
        going_on = question if heard else None  # nothing is looked up for the audio alone
        outcome = await self.carry_out(calls, utterance.screen, heard, desk, words=words, question=going_on)
        undid = any(c.name == "undo" for c in calls)  # the one thing that is done by now
        if outcome.stuck and calls is first and not undid:
            calls = await self._both_heard(first, question, utterance, stuck=True)
            if calls is not first:
                outcome = await self.carry_out(calls, utterance.screen, heard, desk, question=going_on)
        outcome.ms, outcome.calls = took(), calls
        return outcome

    async def seen(
        self, looking: Looking, image: str | None, screen: ScreenContext, desk: Desk | None = None
    ) -> Outcome:
        """What the model makes of the picture it asked for (a data URL).

        Of the screen: without a picture, or when no model can read it, it answers from what it knows; ``desk`` has no way to
        change the network, a picture is no reason to. Of the camera: what it reads there may be drawn, and ``desk`` then
        reads all of it back; without a picture there is no answer."""
        started = time.perf_counter()
        *before, (call, _) = looking.results
        shown = looking.source != "screen"

        def question(result: Fact, seconds: float, *picture: Message) -> Question:
            messages = [*looking.messages, *exchanged([*before, (call, result)], looking.step), *picture]
            tools = _ACTING_WITH_CAMERA if shown else _AFTER_LOOK
            return Question(messages, time.perf_counter() + seconds, tools)

        reply: LLMResponse | None = None
        reason = ""
        if image:
            picture = seen(image, screen, looking.question, source=looking.source, heard=looking.heard)
            try:
                reply = await self._ask(question({"done": True}, self.look_timeout_s, picture), "voice_look")
            except (TimeoutError, DependencyUnavailableError) as exc:
                reason = self._no_answer(exc)
                self._blind_until = time.monotonic() + BLIND_S
        if reply is None and not shown:
            reason = ""
            try:
                reply = await self._ask(question(NO_PICTURE, self.timeout_s), "voice_text")
            except (TimeoutError, DependencyUnavailableError) as exc:
                reason = self._no_answer(exc)
        if reply is None:
            return Outcome(None, reason)
        calls = reply.tool_calls or text_calls(reply.content)
        words = "" if calls else reply.content
        outcome = await self.carry_out(calls, screen, looking.heard, desk, words=words)
        outcome.ms, outcome.calls = round((time.perf_counter() - started) * 1000, 1), calls
        return outcome

    async def carry_out(
        self,
        calls: Sequence[ToolCall],
        screen: ScreenContext,
        heard: str | None,
        desk: Desk | None = None,
        *,
        words: str = "",
        question: Question | None = None,
    ) -> Outcome:
        """Check the calls of a reply and carry them out: the view changes as actions, the edits on a draft. With the
        ``question`` they answer, the model goes on with what they look up."""
        box = ToolBox(
            SlotEnv(screen, self._feeders(), self._substations()),
            self._elements,
            heard=heard,
            drawn=desk.state.refs() if desk else None,
            new_draft=desk.new_draft if desk else None,
            undo=desk.undo if desk else None,
            on_sight=desk is not None and desk.on_sight,
            facts=self._facts,
            sees=question is not None and self._looks() and time.monotonic() >= self._blind_until,
        )
        waiting = desk.state.waiting if desk and question else None
        calls, answered = _completed(calls, waiting, box)
        plan = await box.run(calls)
        if words.strip():
            plan.answer = words.strip()[:TEXT_MAX]
        messages, step = question.messages if question else [], 1
        while question is not None and plan.goes_on and step < self.max_steps:
            messages = [*messages, *exchanged(plan.results, step)]
            step += 1
            last = _ACTING_WITH_CAMERA if screen.camera else _ACTING
            tools = question.tools if step < self.max_steps else last
            try:
                reply = await self._ask(Question(messages, question.until, tools), "voice_text")
            except (TimeoutError, DependencyUnavailableError) as exc:
                self._no_answer(exc)
                break
            if calls := reply.tool_calls or text_calls(reply.content):
                calls, completed = _completed(calls, None if answered else waiting, box)
                answered = answered or completed
                await box.run(calls, plan)
            else:
                plan.goes_on, plan.answer = False, reply.content.strip()[:TEXT_MAX] or None
            found = json.dumps(plan.facts, ensure_ascii=False)
            if plan.answer and invented(plan.answer, f"{question.told}\n{found}"):
                log.info("voice agent: an answer with a figure that was not found", step=step)
                plan.answer = all_told(plan.facts)
        if plan.facts and (plan.goes_on or plan.empty):  # no answer to what was found: said as it is
            plan.answer = all_told(plan.facts)
        outcome = settle(plan, heard or "")
        outcome.feeder, outcome.answered = box.screen.active_feeder, answered
        outcome.about = named(plan.answer, box.found) if plan.answer else ()
        if plan.look:
            looking = Looking(heard or "", plan.look, messages, plan.results, step, plan.look_at)
            if plan.pending is not None:  # the camera has to go on first
                plan.pending.looking = looking
            elif outcome.pending is None:
                outcome.looking = looking
        log.info(
            "voice agent",
            tools=plan.tools,
            steps=step,
            kind=outcome.decision.kind if outcome.decision else None,
            actions=len(plan.actions),
            problems=len(plan.problems),
            asks=plan.asks if plan.question else None,
            looks=outcome.looking.source if outcome.looking else None,
            reason=outcome.reason or None,
            audio=heard is None,
            prompt_version=PROMPT_VERSION,
        )
        return outcome


def _completed(
    calls: Sequence[ToolCall], waiting: Waiting | None, box: ToolBox
) -> tuple[Sequence[ToolCall], bool]:
    """The calls of a reply that answers the app's question go on with what was said after the call that lacked something."""
    if waiting is None or not answers(calls, waiting):
        return calls, False
    box.heard = f"{waiting.heard}, {box.heard}"
    return [*calls, *waiting.rest], True


def _look_at_it(calls: list[ToolCall], words: str, heard: str) -> tuple[list[ToolCall], str]:
    """While the camera is on, "this" is what the user shows: a model that says that it cannot tell what it is has not looked."""
    said = words or " ".join(str(c.arguments.get("text") or c.arguments.get("question") or "") for c in calls)
    talks = all(c.name in ("answer", "ask_user") for c in calls)
    if not talks or not _THIS.search(heard) or not _CANNOT_TELL.search(said.replace("\u2019", "'")):
        return calls, words
    log.info("voice agent: looks at what is shown, which it said it could not tell")
    return [ToolCall("shown", "look", {"question": heard, "source": shown(heard)})], ""


def _answer(calls: Sequence[ToolCall]) -> str:
    """What the calls answer in words."""
    return " ".join(str(c.arguments.get("text") or "") for c in calls if c.name == "answer")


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
            question=question, asks="confirm", look=None,
        )  # fmt: skip
        then = replace(plan, actions=plan.actions[actions:], says=plan.says[says:])
        pending = Pending(question, draft, to_decision(then, heard), plan.pending or plan.waiting)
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
    # A view change is seen anyway: with an answer it is not told as well.
    done = plan.says if plan.draft is not None or not plan.answer else []
    said = [*done, plan.answer, *plan.problems, plan.question]
    if plan.control and kind == "none" and not any(said[len(done) :]):
        kind = "control"
    return VoiceDecision(
        kind=kind,
        tier=4,
        text=heard,
        normalised=heard,
        actions=plan.actions,
        chat_text=plan.chat_text,
        control=plan.control,
        say=" · ".join(s for s in said if s) or None,
        is_answer=plan.answer is not None,
        ask=plan.asks if plan.question else None,
    )
