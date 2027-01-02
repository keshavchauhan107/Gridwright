"""Per-application voice state: the catalogue, the router with its feeder index, the voice agent (V4,
docs/voice-agent.md) with what was said and drawn per browser tab, and the Gridwright Voice status.

:meth:`VoiceRuntime.decide` is the one place a final becomes a decision. In this order: the answer to what the app asked
(a "yes" is read here, by code); noise and the control words, which stay with the catalogue; then the voice agent
(``GRIDWRIGHT_VOICE_AGENT``), whose edits are applied before the decision goes out; and the catalogue when it cannot.

The database can be a remote cloud PostgreSQL (about 0.5 s per round trip), so routing never queries it: feeder
names are loaded once into an in-memory index and refreshed in the background when older than
``FEEDER_TTL_S``. The Gridwright Voice health check runs on one shared HTTP client and is cached for ``STATUS_TTL_S``
(``LOADING_TTL_S`` while the service is still loading its model).
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any

import httpx

from gridwright.core.errors import DependencyUnavailableError
from gridwright.core.logging import get_logger
from gridwright.domain.hierarchy import Feeder, Substation
from gridwright.services.container import Services
from gridwright.services.gridwright_voice_client import GridVoiceClient, SpokenAudio, health_http_client
from gridwright.voice.actions import turns_camera_on
from gridwright.voice.agent import Desk, Looking, Outcome, TurnMemory, Utterance, VoiceAgent
from gridwright.voice.aloud import WAIT, spoken
from gridwright.voice.catalogue import Catalogue, builtin_catalogue
from gridwright.voice.context import ScreenContext, parse_context
from gridwright.voice.drawing.answers import answer, said_no, said_yes, turned_down
from gridwright.voice.drawing.draft import Draft
from gridwright.voice.drawing.edits import Edits
from gridwright.voice.drawing.errors import DrawError
from gridwright.voice.drawing.state import ANSWERED_S, Doubt, DrawState, Pending, Undone, Waiting
from gridwright.voice.drawing.wording import steps_said
from gridwright.voice.early import beyond, borne_out
from gridwright.voice.echo import without_echo
from gridwright.voice.facts import Facts, about_it, told
from gridwright.voice.intent import IntentModel
from gridwright.voice.models import VoiceDecision, VoiceMode
from gridwright.voice.normalise import units_written
from gridwright.voice.router import VoiceRouter, did_you_say, held_back
from gridwright.voice.selectors import Element, current, with_selected
from gridwright.voice.slots import CAMERA_NAMED, FeederIndex, FeederName
from gridwright.voice.toolbox import NOT_SEEN

log = get_logger(__name__)
FEEDER_TTL_S = 30.0
FACTS_TTL_S = 15.0  # what is known of the active feeder, for the agent; an edit made here renews it at once
SESSIONS_MAX = 64  # browser tabs whose recent turns and drawing are kept
ALLOWANCE_NOTICE = "The voice model's free allowance is used up for now, so the command list answered"
ALLOWANCE_NOTICE_EVERY_S = 60.0
STATUS_TTL_S = 10.0
LOADING_TTL_S = (
    2.0  # while Gridwright Voice loads its model: look again soon, so the engine flips once it is in
)
VOICE_READY_S = 600.0  # the voice of the speech service is woken up at most this often
LANGUAGES = ("en", "hi", "auto")
DRAW_EXAMPLES = (  # for the help; anything of the kind works
    "add a 250 kVA transformer",
    "draw a vertical busbar",
    "then two lines",
    "make the second one 100 kVA",
    "put a fuse before it",
    "call it Market",
    "remove the last line",
    "undo",
)
ASK_EXAMPLES = (
    "what is this",
    "how many fuses are there",
    "which is the longest line",
    "zoom to the biggest transformer",
    "what is the total load",
)
LOOK_EXAMPLES = ("what is around this feeder", "is the diagram too crowded")
SHOW_EXAMPLES = ("read this sketch for Riverside substation",)
SHOW_AND_ASK_EXAMPLES = ("what does this plate say", "add the transformer on this plate at S3")
CANNOT_SEE = "I can't look at the screen right now"
NO_PHOTO = "The camera gave no picture. Turn it on and ask again"
NOT_ON_SIGHT = "I change nothing on a picture alone. Say it with the name of the element"
# Words of a request the view change that was applied before the transcript does not cover.
_MORE = re.compile(
    r"\b(?:add|draw|put|place|insert|connect|join|change|set|make|rename|call|remove|delete|undo|extend|swap|replace|"
    r"run|check|calculate|validate|what|which|how|where|why|who|tell|read|scan|import)\b",
    re.I,
)
_TURN_IT_ON = re.compile(r"\W*(?:(?:yes|please|ok|okay)\W+)*(?:turn|switch|put) it on(?:\W+please)?\W*", re.I)
# Upstream stream errors after which the status is cached as "browser" for STATUS_TTL_S instead of being forgotten
# (each mic press would otherwise pay a failed stream).
STICKY_STREAM_ERRORS = ("unauthorised", "busy")


@dataclass
class Session:
    """What lasts between the utterances of one browser tab: the recent turns, and what was drawn and asked."""

    memory: TurnMemory
    drawing: DrawState = field(default_factory=DrawState)
    thread_id: str | None = None  # the chat thread, for the edit history
    looking: Looking | None = None  # the picture the browser was asked for, until something else is said

    def looks_at(self, looking: Looking | None, decision: VoiceDecision) -> VoiceDecision:
        """The decision, with the picture it asks the browser for, if there is one."""
        if looking is not None:
            self.looking = looking
            decision.look, decision.look_at = looking.id, looking.source
        return decision


@dataclass(frozen=True)
class Heard:
    """One transcript on its way to a decision."""

    text: str
    screen: ScreenContext
    tier1: VoiceDecision  # what the catalogue makes of it
    unsure: bool  # the recogniser was not sure of the words: nothing is changed on them
    listened: asyncio.Task[Outcome] | None = None  # the answer on the audio


class VoiceRuntime:
    def __init__(self, services: Services, catalogue: Catalogue | None = None) -> None:
        self.services = services
        self.catalogue = catalogue or builtin_catalogue()
        self.substations = FeederIndex()
        settings = services.settings
        self.router = VoiceRouter(
            self.catalogue,
            FeederIndex(),
            no_speech_max=settings.voice_no_speech_max,
            logprob_min=settings.voice_logprob_min,
        )
        self._loaded_at: float | None = None
        self._lock = asyncio.Lock()
        self._refresh: asyncio.Task[None] | None = None
        self._status: tuple[float, dict[str, Any]] | None = None  # (expires at, status)
        self._http: httpx.AsyncClient | None = None
        self._http_for: str | None = None  # the URL the client was made for (plain http needs no TLS)
        self._retired: list[httpx.AsyncClient] = []
        self._intent: IntentModel | None = None
        self._agent: VoiceAgent | None = None
        self.edits = Edits(services)
        self._facts: dict[
            str, tuple[float, int, Facts]
        ] = {}  # feeder -> (loaded, its changes, what is known)
        self._sessions: dict[str, Session] = {}
        self._allowance_noticed = 0.0
        self._voice_woken: float | None = None
        self._waking: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ feeder index
    async def ready(self) -> VoiceRouter:
        """The router, with feeder names loaded (first call) or being refreshed in the background (stale)."""
        if self._loaded_at is None:
            await self._load()
        elif time.monotonic() - self._loaded_at > FEEDER_TTL_S and (
            self._refresh is None or self._refresh.done()
        ):
            self._refresh = asyncio.create_task(self._load())
        return self.router

    def warm(self) -> None:
        """Start loading the names in the background (a status request or a new stream), without waiting."""
        if self._loaded_at is None and (self._refresh is None or self._refresh.done()):
            self._refresh = asyncio.create_task(self._load())

    async def _load(self) -> None:
        async with self._lock:
            if self._loaded_at is not None and time.monotonic() - self._loaded_at <= FEEDER_TTL_S:
                return  # another caller loaded it while this one waited
            started = time.perf_counter()
            try:
                h = await self.services.hierarchy.get()
                self.router.feeders, self.substations = _names_of(h.feeders), _names_of(h.substations)
                log.info(
                    "voice feeder index",
                    feeders=len(self.router.feeders),
                    ms=round((time.perf_counter() - started) * 1000),
                )
            except Exception:  # the router still works without names: feeder slots then go to the chat
                log.exception("voice feeder index failed")
            self._loaded_at = time.monotonic()

    async def route(
        self,
        text: str,
        context: ScreenContext | dict[str, Any] | None,
        avg_logprob: float | None = None,
        no_speech_prob: float | None = None,
        *,
        thread_id: str | None = None,
        session_id: str | None = None,
        mode: VoiceMode = "command",
        speaking: str | None = None,
    ) -> VoiceDecision:
        """Route one final transcript (``POST /voice/route``: browser speech, or a Yes / No button): text only, no audio.

        ``avg_logprob`` / ``no_speech_prob`` (Gridwright Voice's confidence) feed the gate; ``session_id`` is the browser
        tab the turns and the drawing belong to (without one: the chat thread); ``mode``: see :meth:`dictated`;
        ``speaking``: what the app was reading aloud at that time, of which nothing is taken for the user's words."""
        text = without_echo(text, speaking) if speaking else text
        if mode == "dictate":
            return await self.dictated(text, context, avg_logprob, no_speech_prob)
        session = self.session(session_id or thread_id, thread_id)
        return await self.decide(
            text, context, avg_logprob=avg_logprob, no_speech_prob=no_speech_prob, session=session
        )

    async def dictated(
        self,
        text: str,
        context: ScreenContext | dict[str, Any] | None,
        avg_logprob: float | None = None,
        no_speech_prob: float | None = None,
    ) -> VoiceDecision:
        """The decision for a sentence said in dictate mode. The browser types the words, and only "stop dictation" and
        "stop listening" act: the catalogue knows these, and the agent, which would carry the words out, never sees them."""
        router = await self.ready()
        return router.route(
            units_written(text),
            parse_context(context),
            no_speech_prob=no_speech_prob,
            avg_logprob=avg_logprob,
        )

    async def decide(
        self,
        text: str,
        context: ScreenContext | dict[str, Any] | None,
        *,
        avg_logprob: float | None = None,
        no_speech_prob: float | None = None,
        early: asyncio.Task[Outcome] | None = None,
        session: Session | None = None,
        applied: VoiceDecision | None = None,
    ) -> VoiceDecision:
        """The decision for one final (docs/voice-agent.md section 4), its edits applied.

        Without an agent the catalogue decides (V1-V3, with Tier 2); see :meth:`_with_agent` for the rest.

        ``session``: the browser tab's turns and drawing; one utterance at a time is decided in it.
        ``early``: the agent's call on the audio, started at ``speech_end``: a second reading of what was said, dropped
        when it is not there in time.
        ``applied``: the agent's view change the browser already carried out for this utterance."""
        try:
            decision = await self._decide(text, context, avg_logprob, no_speech_prob, early, session, applied)
        finally:
            _cancel(early)
        return self._aloud(decision)

    async def _decide(
        self,
        text: str,
        context: ScreenContext | dict[str, Any] | None,
        avg_logprob: float | None,
        no_speech_prob: float | None,
        early: asyncio.Task[Outcome] | None,
        session: Session | None,
        applied: VoiceDecision | None,
    ) -> VoiceDecision:
        router = await self.ready()
        started = time.perf_counter()
        text, screen = router.feeders.numbers_joined(units_written(text)), self._screen(context)
        session = session or self.session()
        async with session.drawing.lock:
            drawn = session.drawing.on(screen.active_feeder).refs()
            tier1 = router.route(
                text,
                with_selected(screen, current(screen, drawn)),  # "zoom to it", right after it was drawn
                no_speech_prob=no_speech_prob,
                avg_logprob=avg_logprob,
            )
            agent = self.agent()
            if agent is None:
                decision = await self._catalogue(text, screen, tier1, router, no_speech_prob, avg_logprob)
            else:
                if tier1.kind != "none" or tier1.low_confidence:  # not for a cough
                    session.looking = None
                heard = Heard(text, screen, tier1, router.unreliable(no_speech_prob, avg_logprob), early)
                decision = await self._with_agent(agent, heard, session, applied)
            if decision.look is None:  # else it is decided with the picture
                session.memory.add(text, decision)
        log.info(
            "voice route",
            kind=decision.kind,
            command=decision.command_id,
            tier=decision.tier,
            low_confidence=decision.low_confidence,
            asks=decision.ask,
            ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return decision

    def _screen(self, context: ScreenContext | dict[str, Any] | None) -> ScreenContext:
        """The screen as the browser says, without a camera that may not be used."""
        screen = parse_context(context)
        allowed = self.services.settings.voice_agent_camera
        return screen if allowed or screen.camera is None else screen.model_copy(update={"camera": None})

    async def _with_agent(
        self, agent: VoiceAgent, heard: Heard, session: Session, applied: VoiceDecision | None
    ) -> VoiceDecision:
        """The answer to an open question; what must never go to a model (noise, control words such as "confirm" or "stop
        listening", dictation) and, in ``cost_saver`` mode, any exact command; then the agent, which reads the transcript
        (role ``voice_text``). When it fails the catalogue's decision stands."""
        state = session.drawing.on(heard.screen.active_feeder)
        decision = await self._answered(agent, heard, session)
        if decision is None:
            decision = await self._decided(agent, heard, session, applied)
        if decision.low_confidence:  # "Did you say ...?": a yes says so
            state.doubt = state.doubt or Doubt(heard.text, decision.say or "")
        elsewhere = decision.kind == "control" and decision.control in ("stop", "new_chat")
        if elsewhere or (decision.kind == "chat" and decision.ask is None):
            state.asks(None)  # the conversation goes on elsewhere: a later "yes" is not about the feeder
        decision.ask, decision.question = state.asking or (None, None)
        if (refs := _about(decision)) is not None:
            state.points_at(refs, heard.screen)
        decision.text, decision.normalised = heard.text.strip(), heard.tier1.normalised
        return decision

    async def _decided(
        self, agent: VoiceAgent, heard: Heard, session: Session, applied: VoiceDecision | None
    ) -> VoiceDecision:
        tier1, state = heard.tier1, session.drawing
        exact = tier1.tier == 1
        if _catalogue_only(tier1):
            return tier1
        if tier1.command_id == "edit.undo" and not heard.unsure:
            undone = await self.edits.undo(state, heard.screen, thread_id=session.thread_id)
            return self._undone(undone, state)
        if applied is not None:
            # The words confirm it, correct it, or add the rest of a sentence of which only the view change was heard.
            put_right = beyond(tier1, applied, heard.screen) if exact else None
            if put_right is not None and not put_right.applied:
                return put_right
            if put_right is not None or _covered(heard, applied):
                return applied.model_copy(update={"applied": True})
        if self.services.settings.voice_agent == "cost_saver":
            if exact:
                return tier1
            if (known := await self._about_it(heard, state)) is not None:
                return known
        on_sight = state.waiting is not None and state.waiting.on_sight
        desk = Desk(state) if heard.unsure else self._desk(session, on_sight=on_sight)
        if (asked := state.waiting) is not None and not heard.unsure:
            found = await self.elements(heard.screen.active_feeder)
            args = answer(asked, heard.text, found, heard.screen, state.refs())
            if args is not None:
                calls = [replace(asked.call, arguments=args), *asked.rest]
                outcome = await agent.carry_out(calls, heard.screen, asked.heard, desk)
                state.asks(None)
                if (decision := await self._settled(outcome, heard.screen, session)) is not None:
                    return decision
        pending = state.pending
        said = Utterance(heard.screen, heard.text, listened=heard.listened)
        outcome = await agent.decide(said, session.memory, desk)
        if outcome.waits:  # nothing is changed on words the recogniser was not sure of
            return VoiceDecision(kind="none", tier=4, say=did_you_say(heard.text), low_confidence=True)
        if outcome.answered:
            state.asks(None)
        decision = await self._settled(outcome, heard.screen, session)
        if decision is None:
            if applied is not None and not _MORE.search(heard.text):  # what was done stands
                return self._fallback(applied.model_copy(update={"applied": True}), outcome.reason)
            if (open_ := state.pending or state.waiting) is not None and not exact:
                tier1 = _asking(open_.question, state)  # not for the chat: it does not know the question
            return self._fallback(await self._about_it(heard, state) or tier1, outcome.reason)
        if pending is not None and state.pending is pending and turned_down(heard.text):
            state.asks(None)  # "no, ...": whatever else that was, it was no yes
        if applied is not None:
            decision = beyond(decision, applied, heard.screen)
        return held_back(decision) if heard.unsure else decision

    # ------------------------------------------------------------------ questions and pictures (V4.4)
    async def _about_it(self, heard: Heard, state: DrawState) -> VoiceDecision | None:
        """ "What is this?" about a selected element, answered by code; None for anything else, also with the camera on: then
        it is about what the user shows."""
        about = about_it(heard.text) and heard.screen.camera != "on"
        refs = current(heard.screen, state.refs()) if about else []
        facts = await self.facts(heard.screen.active_feeder) if refs else None
        known = facts.about(refs) if facts else None
        return _say(told(known)).model_copy(update={"is_answer": True}) if known else None

    async def look(
        self,
        look: str,
        image: str | None,
        context: ScreenContext | dict[str, Any] | None,
        *,
        thread_id: str | None = None,
        session_id: str | None = None,
    ) -> VoiceDecision:
        """The rest of a decision that needed a picture (``POST /voice/look``); nothing to do when something else was said in
        the meantime. The model is asked outside the tab's lock, so that the next words need not wait. A picture of the screen
        changes nothing; what is read off one of the camera may be drawn, once the user has said yes to it."""
        decision = await self._look(look, image, context, self.session(session_id or thread_id, thread_id))
        return self._aloud(decision)

    async def _look(
        self, look: str, image: str | None, context: ScreenContext | dict[str, Any] | None, session: Session
    ) -> VoiceDecision:
        screen, agent = self._screen(context), self.agent()
        looking, state = session.looking, session.drawing
        if agent is None or looking is None or looking.id != look:
            return _nothing(state)
        started = time.perf_counter()
        shown = looking.source != "screen"
        desk = self._desk(session, on_sight=True) if shown else Desk(state)
        outcome = await agent.seen(looking, image, screen, desk)
        async with state.lock:
            if session.looking is not looking:
                return _nothing(state)
            session.looking = None
            state.on(screen.active_feeder)
            if shown:
                unsaid = _say(NOT_SEEN if image else NO_PHOTO)
            else:
                unsaid = _say(NOT_ON_SIGHT if outcome.waits else CANNOT_SEE)
            decision = await self._settled(outcome, screen, session) or self._fallback(unsaid, outcome.reason)
            if (refs := _about(decision)) is not None:
                state.points_at(refs, screen)
            decision.ask, decision.question = state.asking or (None, None)
            decision.text = decision.normalised = looking.heard
            session.memory.add(looking.heard, decision)
        log.info(
            "voice look",
            source=looking.source,
            view=screen.view,
            pictured=image is not None,
            answered=outcome.decision is not None,
            ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return decision

    # ------------------------------------------------------------------ replies read aloud (V4.6)
    def _aloud(self, decision: VoiceDecision) -> VoiceDecision:
        """The decision, with what the browser reads aloud of it."""
        decision.speak = spoken(decision) if self.services.settings.voice_replies else None
        return decision

    async def speak(self, text: str) -> SpokenAudio:
        """The text with the voice of Gridwright Voice; raises when there is none."""
        settings = self.services.settings
        if not settings.voice_replies:
            raise DependencyUnavailableError("Replies are not read aloud (GRIDWRIGHT_VOICE_REPLIES)")
        return await GridVoiceClient(settings, self.http_client()).speech(text)

    def wake_voice(self) -> None:
        """Have the speech service load its voice, in the background, for a browser that will read the replies aloud: the
        first one is then not late. It makes the words it needs most often, and keeps them; nobody hears them now."""
        settings, now = self.services.settings, time.monotonic()
        if not settings.voice_url or not settings.voice_replies:
            return
        if self._voice_woken is not None and now - self._voice_woken < VOICE_READY_S:
            return
        self._voice_woken = now
        self._waking = asyncio.create_task(self._wake_voice())

    async def _wake_voice(self) -> None:
        try:
            audio = await self.speak(WAIT)
            async for _ in audio.chunks:
                pass
        except DependencyUnavailableError as exc:
            self._voice_woken = None  # it may be downloading its files: ask again with the next stream
            log.info("no voice yet", reason=exc.message)

    # ------------------------------------------------------------------ drawing by voice (V4.3)
    def _desk(self, session: Session, *, on_sight: bool = False) -> Desk:
        """For words that are sure. ``on_sight``: what is drawn was read off a picture of the camera."""
        state = session.drawing

        async def new_draft(screen: ScreenContext) -> Draft:
            return await self.edits.draft(state, screen, on_sight=on_sight)

        async def undo(screen: ScreenContext, steps: int) -> Undone:
            return await self.edits.undo(state, screen, steps, session.thread_id)

        return Desk(state, new_draft, undo, on_sight)

    async def _answered(self, agent: VoiceAgent, heard: Heard, session: Session) -> VoiceDecision | None:
        """What a yes, a no or an "undo" does to the app's open question; None when the words are none of these."""
        state, control = session.drawing, heard.tier1.control
        doubt, state.doubt = state.doubt, None  # "Did you say ...?" is about the next words only
        if doubt is not None:
            if control == "confirm" or said_yes(heard.text, doubt.text):
                if heard.unsure:
                    state.doubt = doubt
                    return VoiceDecision(
                        kind="none", tier=4, say=did_you_say(doubt.text), low_confidence=True
                    )
                sure = Heard(doubt.text, heard.screen, self.router.route(doubt.text, heard.screen), False)
                answered = await self._answered(agent, sure, session)
                return answered or await self._decided(agent, sure, session, None)
            if control in ("cancel", "reject") or said_no(heard.text, doubt.text):
                return _say("Okay. Say it again")
        asked = state.pending or state.waiting
        if asked is None:
            return None
        if control in ("cancel", "reject") or said_no(heard.text, asked.question):
            state.asks(None)
            return _say("Okay, left as it is")
        if heard.tier1.command_id == "edit.undo":
            state.asks(None)
            return _say("Dropped. Say undo again to take back the last change")
        pending = state.pending
        camera = pending is not None and pending.decision is not None and pending.draft is None
        yes = control == "confirm" or said_yes(heard.text, asked.question)
        if not (yes or (camera and _TURN_IT_ON.fullmatch(heard.text))):
            return None
        # a yes that does not answer the question ("How many kVA?"), or one that may have been a cough
        if pending is None or heard.unsure:
            return _asking(asked.question, state)
        state.asks(None)
        if pending.undo is not None:
            return self._undone(
                await self.edits.undo_record(pending.undo, state, heard.screen, session.thread_id), state
            )
        assert pending.decision is not None
        if pending.draft is None:  # the camera
            state.asks(pending.then)
            return session.looks_at(pending.looking, pending.decision)
        return await self._applied(pending.draft, pending.decision, pending.then, heard.screen, session)

    async def _settled(
        self, outcome: Outcome, screen: ScreenContext, session: Session
    ) -> VoiceDecision | None:
        """The outcome's decision, with its edits applied and its question open; None when there is none."""
        if outcome.decision is None:
            return None
        state = session.drawing.on(outcome.feeder)  # "open feeder X and delete the breaker" asks about X
        session.looks_at(outcome.looking, outcome.decision)
        asked = outcome.pending or outcome.waiting
        if outcome.draft is not None:
            return await self._applied(outcome.draft, outcome.decision, asked, screen, session)
        if asked is not None:
            state.asks(asked)
        if outcome.about:
            state.points_at(outcome.about, screen, ANSWERED_S)
        return outcome.decision

    async def _applied(
        self,
        draft: Draft,
        decision: VoiceDecision,
        asked: Pending | Waiting | None,
        screen: ScreenContext,
        session: Session,
    ) -> VoiceDecision:
        """Apply the edits, then hand out the decision that shows them; ``asked``: what it asks after that."""
        state = session.drawing
        state.asks(asked)
        try:
            await self.edits.apply(draft, state, screen, session.thread_id)
        except DrawError as exc:
            state.asks(None)
            shown = {"type": "network_changed", "feeder": draft.feeder, "ids": []}  # as it is now
            return VoiceDecision(kind="ui", tier=4, actions=[shown], say=exc.message, failed=True)
        return decision

    def _undone(self, undone: Undone, state: DrawState) -> VoiceDecision:
        """What an "undo" that needed no model does in the browser."""
        if undone.pending is not None:
            state.asks(undone.pending)
            return _asking(undone.say, state)
        if not undone.changed:
            return _say(undone.say)
        shown = {"type": "network_changed", "feeder": state.feeder, "ids": list(undone.shown)}
        return VoiceDecision(kind="ui", tier=4, actions=[shown], say=undone.say)

    async def _catalogue(
        self,
        text: str,
        screen: ScreenContext,
        decision: VoiceDecision,
        router: VoiceRouter,
        no_speech_prob: float | None,
        avg_logprob: float | None,
    ) -> VoiceDecision:
        """V1-V3 routing: the catalogue's decision, and Tier 2 for what it did not match."""
        if decision.tier == 3 and (intent := self.intent()) is not None:
            # Tier 2: the patterns did not match; a small model may still see a catalogue command in the words
            picked = await intent.pick(text, screen, router.env(screen))
            if picked is not None and turns_camera_on(picked.actions) and not CAMERA_NAMED.search(text):
                picked = None  # only words that name the camera turn it on
            if picked is not None:
                decision = router.gate(picked, no_speech_prob, avg_logprob)
        return decision

    def _fallback(self, decision: VoiceDecision, reason: str) -> VoiceDecision:
        """The catalogue's decision when the agent gave none; says once a minute that the free allowance ran out."""
        now = time.monotonic()
        if reason == "allowance" and now - self._allowance_noticed >= ALLOWANCE_NOTICE_EVERY_S:
            self._allowance_noticed = now
            if decision.kind in ("ui", "none"):
                decision.say = f"{ALLOWANCE_NOTICE}. {decision.say}" if decision.say else ALLOWANCE_NOTICE
        return decision

    def help(self) -> list[dict[str, Any]]:
        """The "What can I say?" list: how to draw, what to ask and what to show, when there is an agent to understand it, and
        the catalogue."""
        camera = self.services.settings.voice_agent_camera
        commands = [c.help() for c in self.catalogue.commands if camera or not c.id.startswith("camera.")]
        if self.agent() is None:
            return commands
        asking = [*ASK_EXAMPLES, *(LOOK_EXAMPLES if self.looks() else ())]
        showing = [*SHOW_EXAMPLES, *(SHOW_AND_ASK_EXAMPLES if self.looks() else ())]
        return [
            {"id": "draw.agent", "kind": "ui", "examples": list(DRAW_EXAMPLES), "say": None},
            {"id": "ask.agent", "kind": "none", "examples": asking, "say": None},
            *([{"id": "camera.agent", "kind": "ui", "examples": showing, "say": None}] if camera else []),
            *commands,
        ]

    # ------------------------------------------------------------------ voice agent (V4)
    def agent(self) -> VoiceAgent | None:
        """The voice agent, unless ``GRIDWRIGHT_VOICE_AGENT=off`` or no LLM is configured."""
        settings = self.services.settings
        llm = self.services.extras.get("llm")
        if settings.voice_agent == "off" or llm is None:
            return None
        if self._agent is None or self._agent.llm is not llm:
            self._agent = VoiceAgent(
                llm,
                lambda: self.router.feeders,
                self.elements,
                facts=self.facts,
                looks=self.looks,
                substations=lambda: self.substations,
                timeout_s=settings.voice_agent_timeout_seconds,
                hedge_s=settings.voice_agent_hedge_seconds,
                max_steps=settings.voice_agent_max_steps,
                look_timeout_s=settings.voice_agent_look_timeout_seconds,
            )
        return self._agent

    def hears(self) -> bool:
        """Whether the utterance audio goes to the agent: allowed, and the voice model is not known to be deaf."""
        return self.services.settings.voice_agent_send_audio and self._accepts("voice", "audio")

    def looks(self) -> bool:
        """Whether the agent may ask for a picture: allowed, and there is a model for it."""
        return self.services.settings.voice_agent_look and self._accepts("voice_look", "image")

    def _accepts(self, role: str, kind: str) -> bool:
        accepts = getattr(self.services.extras.get("llm"), "accepts", None)
        return callable(accepts) and accepts(role, kind) is not False

    def start_agent(
        self, audio: bytes, context: ScreenContext, session: Session
    ) -> asyncio.Task[Outcome] | None:
        """Ask the agent at ``speech_end``, on the audio alone, while Whisper transcribes (``voice_agent_early``). Not when
        the app has asked something: the words are most likely the answer, and that needs the transcript."""
        agent = self.agent()
        if agent is None or not self.services.settings.voice_agent_early or not audio or not self.hears():
            return None
        state, screen = session.drawing, self._screen(context)
        if state.lock.locked() or state.on(screen.active_feeder).asking:
            return None
        return asyncio.create_task(agent.decide(Utterance(screen, None, audio), session.memory, Desk(state)))

    async def elements(self, feeder: str | None) -> list[Element]:
        """The feeder's elements for the agent's targets."""
        facts = await self.facts(feeder)
        return facts.elements if facts else []

    async def facts(self, feeder: str | None) -> Facts | None:
        """What is known of the feeder, cached for ``FACTS_TTL_S`` or until it is edited."""
        if not feeder:
            return None
        changes = self.services.networks.changes[feeder]
        now = time.monotonic()
        self._facts = {code: known for code, known in self._facts.items() if now - known[0] < FACTS_TTL_S}
        cached = self._facts.get(feeder)
        if cached and cached[1] == changes:
            return cached[2]
        try:
            network = await self.services.networks.get(feeder)
            library = await self.services.store.library()
            nominal_kv = await self.edits.nominal_kv(feeder)
        except Exception:  # an unknown feeder or a database hiccup: targets then match nothing
            log.exception("voice agent: feeder not loaded", feeder=feeder)
            return None
        facts = Facts(network, library, name=self.router.feeders.name_of(feeder), nominal_kv=nominal_kv)
        self._facts[feeder] = (time.monotonic(), changes, facts)
        return facts

    def session(self, key: str | None = None, thread_id: str | None = None) -> Session:
        """The turns and the drawing of a browser tab; the oldest tabs are forgotten. Without a key: a new one, which the
        caller keeps."""
        session = self._sessions.pop(key, None) if key else None
        if session is None:
            session = Session(TurnMemory(self.services.settings.voice_agent_recent_turns))
        if key:
            self._sessions[key] = session  # most recent last
            while len(self._sessions) > SESSIONS_MAX:
                self._sessions.pop(next(iter(self._sessions)))
        session.thread_id = thread_id or session.thread_id
        return session

    def intent(self) -> IntentModel | None:
        """Tier 2, when it is on and an LLM is configured (``services.extras["llm"]``, attached at startup)."""
        settings = self.services.settings
        llm = self.services.extras.get("llm")
        if not settings.voice_intent_model or llm is None:
            return None
        if self._intent is None or self._intent.llm is not llm:
            self._intent = IntentModel(
                llm,
                self.catalogue,
                timeout_s=settings.voice_intent_timeout_seconds,
                max_words=settings.voice_intent_max_words,
            )
        return self._intent

    # ------------------------------------------------------------------ Gridwright Voice
    def language(self, requested: Any = None) -> str:
        """The stream language: the client's choice when valid, else ``GRIDWRIGHT_VOICE_LANGUAGE``."""
        if isinstance(requested, str) and requested in LANGUAGES:
            return requested
        configured = self.services.settings.voice_language
        return configured if configured in LANGUAGES else "en"

    async def status(self) -> dict[str, Any]:
        """Which speech engine the browser should use: ``gridwright-voice`` when the service answers with its model loaded
        and the app's key accepted, else ``browser``; ``error`` says why a reachable service is not used."""
        settings = self.services.settings
        out = self._base_status()
        if not settings.voice_url:
            return out
        if self._status is not None and time.monotonic() < self._status[0]:
            return dict(self._status[1])
        ttl = STATUS_TTL_S
        try:
            health = await GridVoiceClient(settings, self.http_client()).health()
            out["reachable"] = True
            out["model"] = health.get("model")
            state = health.get("status", "ok")
            if health.get("auth") == "invalid":
                out["error"] = "unauthorised"
                log.warning("grid voice rejects the app's API key (GRIDWRIGHT_VOICE_API_KEY)")
            elif state != "ok":
                out["error"] = str(state)
            elif health.get("loaded") is False:
                out["error"] = "loading"
                ttl = LOADING_TTL_S
            else:
                out["engine"] = "gridwright-voice"
        except DependencyUnavailableError as exc:
            log.info("grid voice unavailable", reason=exc.message)
        self._status = (time.monotonic() + ttl, dict(out))
        return out

    def _base_status(self) -> dict[str, Any]:
        return {
            "engine": "browser",
            "configured": bool(self.services.settings.voice_url),
            "reachable": False,
            "model": None,
            "language": self.language(),
            "error": None,
            "camera": self.services.settings.voice_agent_camera,
            "replies": self.services.settings.voice_replies,
        }

    def forget_status(self) -> None:
        """Check the service again on the next status request (e.g. after a stream failed to open)."""
        self._status = None

    def remember_stream_error(self, code: str) -> None:
        """After the service refused a stream (``unauthorised``, ``busy``): answer ``browser`` with that ``error``
        for ``STATUS_TTL_S`` instead of sending every mic press into another refused stream. Other failures only
        forget the cached status."""
        if code not in STICKY_STREAM_ERRORS:
            self.forget_status()
            return
        previous = self._status[1] if self._status is not None else {}
        out = {**self._base_status(), "reachable": True, "model": previous.get("model"), "error": code}
        self._status = (time.monotonic() + STATUS_TTL_S, out)

    def http_client(self) -> httpx.AsyncClient:
        """The shared HTTP client for Gridwright Voice's ``/health`` (created on first use, closed by :meth:`aclose`)."""
        url = self.services.settings.voice_url
        if self._http is None or self._http.is_closed or self._http_for != url:
            if self._http is not None and not self._http.is_closed:
                self._retired.append(self._http)  # the URL changed (TLS or not): closed with the runtime
            self._http, self._http_for = health_http_client(url), url
        return self._http

    async def aclose(self) -> None:
        await self.edits.aclose()
        _cancel(self._waking)
        for client in (*self._retired, self._http):
            if client is not None:
                await client.aclose()
        self._http, self._retired = None, []


def _names_of(entities: Iterable[Feeder | Substation]) -> FeederIndex:
    return FeederIndex.build(FeederName(e.code, e.name, tuple(e.aliases)) for e in entities)


def _catalogue_only(decision: VoiceDecision) -> bool:
    """Decided by the catalogue whatever the mode: noise, and control and dictation words (also when the gate
    held them back: 'Did you say "yes"?'). A model never approves, cancels or stops anything."""
    if decision.kind == "none" and not decision.low_confidence:
        return True  # empty or noise only
    return decision.tier == 1 and (decision.kind in ("control", "dictate") or decision.control is not None)


def _covered(heard: Heard, applied: VoiceDecision) -> bool:
    """Whether the view change that was applied before the transcript is all the words ask for."""
    if _MORE.search(heard.text) or steps_said(heard.text) > len(applied.actions):
        return False
    return borne_out(applied, heard.tier1.normalised)


def _about(decision: VoiceDecision) -> tuple[str, ...] | None:
    """The elements the user is looking at after a decision; None when it does not say (an edit is remembered as one)."""
    for action in reversed(decision.actions):
        match action.get("type"):
            case "select_elements":
                return tuple(action.get("ids") or ())
            case "zoom_to_element" | "open_properties":
                return (str(action["id"]),)
            case "clear_selection":
                return ()
            case "network_changed" | "focus_feeder":
                return None
    return None


def _say(text: str) -> VoiceDecision:
    return VoiceDecision(kind="none", tier=4, say=text)


def _nothing(state: DrawState) -> VoiceDecision:
    """Nothing to do: only what the app still asks."""
    ask, question = state.asking or (None, None)
    return VoiceDecision(kind="none", tier=4, ask=ask, question=question)


def _asking(question: str, state: DrawState) -> VoiceDecision:
    """The app's open question, asked (again)."""
    return VoiceDecision(kind="none", tier=4, say=question, ask="confirm" if state.pending else "answer")


def _cancel(task: asyncio.Task[Any] | None) -> None:
    if task is not None and not task.done():
        task.cancel()


def voice_runtime(services: Services) -> VoiceRuntime:
    runtime = services.extras.get("voice")
    if runtime is None:
        runtime = services.extras["voice"] = VoiceRuntime(services)
        services.extras.setdefault("closers", []).append(runtime.aclose)  # run on app shutdown (main.py)
    return runtime
