"""Per-application voice state: the catalogue, the router with its feeder index, the voice agent (V4,
docs/voice-agent.md) and the Gridwright Voice status.

:meth:`VoiceRuntime.decide` is the one place a final becomes a decision: the catalogue keeps noise and the control
words, the voice agent decides the rest (``GRIDWRIGHT_VOICE_AGENT``), and the catalogue answers when it cannot.

The database can be a remote cloud PostgreSQL (about 0.5 s per round trip), so routing never queries it: feeder
names are loaded once into an in-memory index and refreshed in the background when older than
``FEEDER_TTL_S``. The Gridwright Voice health check runs on one shared HTTP client and is cached for ``STATUS_TTL_S``
(``LOADING_TTL_S`` while the service is still loading its model).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from gridwright.core.errors import DependencyUnavailableError
from gridwright.core.logging import get_logger
from gridwright.services.container import Services
from gridwright.services.gridwright_voice_client import GridVoiceClient, health_http_client
from gridwright.voice.actions import VIEW_ONLY_ACTION_TYPES
from gridwright.voice.agent import Outcome, TurnMemory, Utterance, VoiceAgent
from gridwright.voice.catalogue import Catalogue, builtin_catalogue
from gridwright.voice.context import ScreenContext, parse_context
from gridwright.voice.intent import IntentModel
from gridwright.voice.models import VoiceDecision
from gridwright.voice.router import VoiceRouter
from gridwright.voice.selectors import Element, elements
from gridwright.voice.slots import FeederIndex, FeederName

log = get_logger(__name__)
FEEDER_TTL_S = 30.0
ELEMENTS_TTL_S = (
    15.0  # the active feeder's elements for the agent's targets (V4.2 only views: no edits to follow)
)
MEMORIES_MAX = 64  # threads whose recent voice turns are kept (POST /voice/route)
ALLOWANCE_NOTICE = "The voice model's free allowance is used up for now, so the command list answered"
ALLOWANCE_NOTICE_EVERY_S = 60.0
STATUS_TTL_S = 10.0
LOADING_TTL_S = (
    2.0  # while Gridwright Voice loads its model: look again soon, so the engine flips once it is in
)
LANGUAGES = ("en", "hi", "auto")
# Upstream stream errors after which the status is cached as "browser" for STATUS_TTL_S instead of being forgotten
# (each mic press would otherwise pay a failed stream).
STICKY_STREAM_ERRORS = ("unauthorised", "busy")


class VoiceRuntime:
    def __init__(self, services: Services, catalogue: Catalogue | None = None) -> None:
        self.services = services
        self.catalogue = catalogue or builtin_catalogue()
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
        self._elements: dict[str, tuple[float, list[Element]]] = {}
        self._memories: dict[str, TurnMemory] = {}
        self._allowance_noticed = 0.0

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
        """Start loading the feeder names in the background (a status request or a new stream), without waiting."""
        if self._loaded_at is None and (self._refresh is None or self._refresh.done()):
            self._refresh = asyncio.create_task(self._load())

    async def _load(self) -> None:
        async with self._lock:
            if self._loaded_at is not None and time.monotonic() - self._loaded_at <= FEEDER_TTL_S:
                return  # another caller loaded it while this one waited
            started = time.perf_counter()
            try:
                h = await self.services.hierarchy.get()
                self.router.feeders = FeederIndex.build(
                    FeederName(f.code, f.name, tuple(f.aliases)) for f in h.feeders
                )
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
    ) -> VoiceDecision:
        """Route one final transcript (``POST /voice/route``, browser speech): text only, no audio.

        ``avg_logprob`` / ``no_speech_prob`` (Gridwright Voice's confidence) feed the gate; ``thread_id`` keeps the
        voice agent's recent turns per chat thread."""
        memory = self.memory(thread_id) if thread_id else None
        return await self.decide(
            text, context, avg_logprob=avg_logprob, no_speech_prob=no_speech_prob, memory=memory
        )

    async def decide(
        self,
        text: str,
        context: ScreenContext | dict[str, Any] | None,
        *,
        avg_logprob: float | None = None,
        no_speech_prob: float | None = None,
        early: asyncio.Task[Outcome] | None = None,
        memory: TurnMemory | None = None,
        applied: VoiceDecision | None = None,
    ) -> VoiceDecision:
        """The decision for one final (docs/voice-agent.md section 4).

        The catalogue first decides what must never go to a model: noise, control words ("confirm", "stop
        listening", dictation) and, in ``cost_saver`` mode, any exact match. Everything else goes to the voice
        agent, which reads the transcript (role ``voice_text``). Without an agent, or when it fails, the catalogue's
        decision stands (V1-V3: Tier 2 only when the agent is off).

        ``early``: the agent's call on the audio, started at ``speech_end``; it only counts when its view change was
        applied before the transcript came, and is cancelled otherwise.

        ``applied``: the agent's view change the browser already carried out for this utterance. The transcript then
        only adds what the catalogue is sure of: a control word, or an exact command that says something else."""
        router = await self.ready()
        started = time.perf_counter()
        screen = parse_context(context)
        tier1 = router.route(text, screen, no_speech_prob=no_speech_prob, avg_logprob=avg_logprob)
        agent = self.agent()
        reason = ""
        if applied is not None:
            exact = tier1.tier == 1 and tier1.kind in ("ui", "chat") and tier1.actions != applied.actions
            if _catalogue_only(tier1) or exact:
                decision = tier1
            else:
                heard = {"text": text.strip(), "normalised": tier1.normalised}
                decision = applied.model_copy(update={"applied": True, **heard})
        elif agent is None:
            _cancel(early)
            decision = await self._catalogue(text, screen, tier1, router, no_speech_prob, avg_logprob)
        elif _catalogue_only(tier1) or (
            self.services.settings.voice_agent == "cost_saver" and tier1.tier == 1
        ):
            _cancel(early)
            decision = tier1
        else:
            _cancel(early)  # not a view change, or not there yet: the transcript is the better basis
            outcome = await agent.decide(Utterance(screen, text), memory)
            if outcome.decision is not None:
                decision = outcome.decision
                decision.text, decision.normalised = text.strip(), tier1.normalised
                decision = router.gate(
                    decision, no_speech_prob, avg_logprob
                )  # an unsure transcript starts no chat
            else:
                reason = outcome.reason
                decision = self._fallback(tier1, reason)
        if memory is not None:
            memory.add(text, decision)
        log.info(
            "voice route",
            kind=decision.kind,
            command=decision.command_id,
            tier=decision.tier,
            low_confidence=decision.low_confidence,
            fallback=reason or None,
            ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return decision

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
                timeout_s=settings.voice_agent_timeout_seconds,
                hedge_s=settings.voice_agent_hedge_seconds,
            )
        return self._agent

    def hears(self) -> bool:
        """Whether the utterance audio goes to the agent: allowed, and the voice model is not known to be deaf."""
        if not self.services.settings.voice_agent_send_audio:
            return False
        accepts = getattr(self.services.extras.get("llm"), "accepts", None)
        return callable(accepts) and accepts("voice", "audio") is not False

    def start_agent(
        self, audio: bytes, context: ScreenContext, memory: TurnMemory | None
    ) -> asyncio.Task[Outcome] | None:
        """Ask the agent at ``speech_end``, on the audio alone, while Whisper transcribes (``voice_agent_early``)."""
        agent = self.agent()
        if agent is None or not self.services.settings.voice_agent_early or not audio or not self.hears():
            return None
        return asyncio.create_task(agent.decide(Utterance(context, None, audio), memory))

    async def elements(self, feeder: str | None) -> list[Element]:
        """The feeder's elements for the agent's targets, cached for ``ELEMENTS_TTL_S``."""
        if not feeder:
            return []
        cached = self._elements.get(feeder)
        if cached is not None and time.monotonic() - cached[0] < ELEMENTS_TTL_S:
            return cached[1]
        try:
            network = await self.services.networks.get(feeder)
            library = await self.services.store.library()
        except Exception:  # an unknown feeder or a database hiccup: targets then match nothing
            log.exception("voice agent: feeder elements not loaded", feeder=feeder)
            return []
        found = elements(network, library)
        self._elements[feeder] = (time.monotonic(), found)
        return found

    def memory(self, key: str) -> TurnMemory:
        """The recent voice turns of a chat thread (``POST /voice/route``); the oldest threads are forgotten."""
        memory = self._memories.pop(key, None) or TurnMemory(self.services.settings.voice_agent_recent_turns)
        self._memories[key] = memory  # most recent last
        while len(self._memories) > MEMORIES_MAX:
            self._memories.pop(next(iter(self._memories)))
        return memory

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
        for client in (*self._retired, self._http):
            if client is not None:
                await client.aclose()
        self._http, self._retired = None, []


def _catalogue_only(decision: VoiceDecision) -> bool:
    """Decided by the catalogue whatever the mode: noise, and control and dictation words (also when the gate
    held them back: 'Did you say "yes"?'). A model never approves, cancels or stops anything."""
    if decision.kind == "none" and not decision.low_confidence:
        return True  # empty or noise only
    return decision.tier == 1 and (decision.kind in ("control", "dictate") or decision.control is not None)


def view_only(decision: VoiceDecision, screen: ScreenContext) -> bool:
    """A decision that only changes what is shown: the one kind that may be applied before the transcript.

    Opening the feeder that is already on screen is not worth it: the listening model says so when it did not catch
    what was asked ("show the entire feeder"), so that waits for the transcript."""
    if any(
        a.get("type") == "focus_feeder" and a.get("feeder") == screen.active_feeder for a in decision.actions
    ):
        return False
    types = [a.get("type") for a in decision.actions]
    return decision.kind == "ui" and bool(types) and all(t in VIEW_ONLY_ACTION_TYPES for t in types)


def _cancel(task: asyncio.Task[Any] | None) -> None:
    if task is not None and not task.done():
        task.cancel()


def voice_runtime(services: Services) -> VoiceRuntime:
    runtime = services.extras.get("voice")
    if runtime is None:
        runtime = services.extras["voice"] = VoiceRuntime(services)
        services.extras.setdefault("closers", []).append(runtime.aclose)  # run on app shutdown (main.py)
    return runtime
