"""Per-application voice state: the catalogue, the router with its feeder index, and the Gridwright Voice status.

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
from gridwright.voice.catalogue import Catalogue, builtin_catalogue
from gridwright.voice.context import ScreenContext
from gridwright.voice.intent import IntentModel
from gridwright.voice.models import VoiceDecision
from gridwright.voice.router import VoiceRouter
from gridwright.voice.slots import FeederIndex, FeederName

log = get_logger(__name__)
FEEDER_TTL_S = 30.0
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
    ) -> VoiceDecision:
        """Route one final; ``avg_logprob`` / ``no_speech_prob`` (Gridwright Voice's confidence) feed the gate."""
        router = await self.ready()
        started = time.perf_counter()
        decision = router.route(text, context, no_speech_prob=no_speech_prob, avg_logprob=avg_logprob)
        if decision.tier == 3 and (intent := self.intent()) is not None:
            # Tier 2: the patterns did not match; a small model may still see a catalogue command in the words
            picked = await intent.pick(text, context, router.env(context))
            if picked is not None:
                decision = router.gate(picked, no_speech_prob, avg_logprob)
        log.info(
            "voice route",
            kind=decision.kind,
            command=decision.command_id,
            tier=decision.tier,
            low_confidence=decision.low_confidence,
            ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return decision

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


def voice_runtime(services: Services) -> VoiceRuntime:
    runtime = services.extras.get("voice")
    if runtime is None:
        runtime = services.extras["voice"] = VoiceRuntime(services)
        services.extras.setdefault("closers", []).append(runtime.aclose)  # run on app shutdown (main.py)
    return runtime
