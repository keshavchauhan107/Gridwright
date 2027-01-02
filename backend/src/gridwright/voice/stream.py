"""The voice stream proxy: browser ``WS /api/v1/voice/stream`` ↔ Gridwright Voice ``WS /v1/stream``.

Protocol (docs/voice-control.md section 7.1). The browser sends ``start`` first (language, screen context,
thread id, session id), then binary PCM16LE mono 16 kHz frames, ``context`` whenever the screen changes, ``speaking`` when
it begins and stops reading a reply aloud (its echo in the microphone is not taken for the user) and ``stop`` at the end.
This side opens the Gridwright Voice stream with the catalogue's ``prompt``, pumps the audio up and relays
every event down unchanged, except ``final``, which gets the router's ``decision`` for the latest screen context
(routed with the final's ``avg_logprob`` / ``no_speech_prob`` for the confidence gate). On the browser's ``stop``
the proxy forwards ``stop`` and keeps relaying until Gridwright Voice has flushed and closed (at most ``STOP_FLUSH_S``),
then closes the browser socket with 1000. When Gridwright Voice is not configured or not reachable, refuses the stream
(logged at warning with its code; after ``unauthorised`` or ``busy`` the status is cached as ``browser``) or breaks
off, the browser gets ``{"type": "error", "code": "engine_unavailable"}`` and the socket closes with 1013; it then
uses Web Speech.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from dataclasses import dataclass
from typing import Any

from starlette.websockets import WebSocket, WebSocketState

from gridwright.core.errors import DependencyUnavailableError
from gridwright.core.logging import get_logger
from gridwright.services.gridwright_voice_client import GridVoiceClient, GridVoiceStream, GridVoiceStreamError
from gridwright.voice.agent import Outcome
from gridwright.voice.context import ScreenContext, parse_context
from gridwright.voice.early import view_only
from gridwright.voice.echo import OwnVoice
from gridwright.voice.media import PcmRing, wav
from gridwright.voice.models import SPOKEN_MAX_CHARS, VoiceDecision
from gridwright.voice.normalise import units_written
from gridwright.voice.runtime import VoiceRuntime

log = get_logger(__name__)
SAMPLE_RATE = 16000
START_TIMEOUT_S = 10.0
# After the browser's stop: how long Gridwright Voice may take to send the last finals and close (F4).
STOP_FLUSH_S = 30.0
CLOSE_NORMAL = 1000
CLOSE_POLICY = 1008  # protocol violation (no start message)
CLOSE_TRY_AGAIN = 1013  # Gridwright Voice unavailable: the browser falls back to Web Speech
MAX_TEXT_MESSAGE = 64 * 1024
CLIP_PAD_MS = 100  # audio kept around the utterance's span when it goes to the voice agent
OPENING_S = 5.0  # how long the browser may take to open a feeder
MODES = ("command", "dictate")


@dataclass(frozen=True)
class Opening:
    """A feeder the browser was told to open and has not reported yet."""

    feeder: str
    passing: frozenset[str | None]  # what it may still report until then: the feeders it is leaving
    until: float


class VoiceStreamProxy:
    def __init__(self, websocket: WebSocket, runtime: VoiceRuntime) -> None:
        self.ws = websocket
        self.runtime = runtime
        self.context = ScreenContext()  # as the browser last reported it; see ``screen``
        self._opening: Opening | None = None
        self.thread_id: str | None = None
        self.session = (
            runtime.session()
        )  # the tab's recent turns and drawing, once the browser says which tab it is
        # "dictate": the browser types what is said, so nothing goes to the voice agent (start / context "mode")
        self.mode = "command"
        self.ring = PcmRing()  # the audio sent, for the voice agent's clip of each utterance
        self.own = OwnVoice()  # what the browser reads aloud
        self._send_lock = asyncio.Lock()
        self._upstream_ready = False
        self._refused: str | None = None  # the code of Gridwright Voice's error event before ready
        self._early: dict[str, asyncio.Task[Outcome]] = {}  # utterance id -> agent call started at speech_end
        self._watchers: set[asyncio.Task[None]] = set()  # each sends its early call's view change
        # utterance id -> the view change sent before its final, and the screen it was said on
        self._applied: dict[str, tuple[VoiceDecision, ScreenContext]] = {}
        self._finals: asyncio.Task[None] | None = None  # the last final's decision; finals go out in order

    async def run(self) -> None:
        """Serve one accepted browser socket until either side ends the stream."""
        start = await self._receive_start()
        if start is None:
            return
        self.context = parse_context(start.get("context"))
        self.thread_id = _id(start.get("thread_id"))
        # "Then two lines" goes on from what was drawn before the microphone was switched off and on again.
        self.session = self.runtime.session(_id(start.get("session_id")) or self.thread_id, self.thread_id)
        self.mode = _mode(start.get("mode"), self.mode)
        if start.get("replies") is True:
            self.runtime.wake_voice()
        try:
            await self._serve(start)
        finally:
            pending = [*self._early.values(), *self._watchers, *([self._finals] if self._finals else [])]
            for task in pending:
                task.cancel()  # the browser is gone: nobody reads these decisions

    async def _serve(self, start: dict[str, Any]) -> None:
        self.runtime.warm()  # feeder names load while the upstream connects
        try:
            upstream = await GridVoiceClient(self.runtime.services.settings).open_stream(
                self._upstream_start(start)
            )
        except DependencyUnavailableError as exc:
            code = exc.upstream_code if isinstance(exc, GridVoiceStreamError) else None
            if code:  # the service refused at once: tell the browser why, as on the relay path
                self._log_refusal(code, exc.message)
                with contextlib.suppress(Exception):
                    await self._send({"type": "error", "code": code, "message": exc.message})
            self._upstream_failed(code)
            await self._fail("engine_unavailable", exc.message)
            return
        log.info("voice stream open", thread=self.thread_id)
        try:
            await self._relay(upstream)
        finally:
            await upstream.close()
            log.info("voice stream closed", thread=self.thread_id)

    @property
    def screen(self) -> ScreenContext:
        """The screen the next words are about. Right after "open feeder X" the browser still reports the feeder it is
        leaving, and "add a line" must not land there."""
        there = self._opening
        if there is None or time.monotonic() > there.until:
            return self.context
        return self.context.model_copy(
            update={
                "active_feeder": there.feeder,
                "active_feeder_name": None,
                "selected": None,
                "selection": [],
            }
        )

    def _reported(self, context: ScreenContext) -> None:
        """The browser's screen, as it says."""
        there, now = self._opening, context.active_feeder
        if there is not None and (now == there.feeder or now not in there.passing):
            self._opening = None  # it is there, or the user went elsewhere
        self.context = context

    def _opens(self, decision: VoiceDecision) -> None:
        for action in decision.actions:
            feeder, before = action.get("feeder"), self._opening
            if action.get("type") != "focus_feeder" or not feeder:
                continue
            if before is not None or feeder != self.context.active_feeder:
                leaving = {self.context.active_feeder} | (
                    {before.feeder, *before.passing} if before else set()
                )
                self._opening = Opening(feeder, frozenset(leaving), time.monotonic() + OPENING_S)

    def _upstream_start(self, start: dict[str, Any]) -> dict[str, Any]:
        """Gridwright Voice's start message: sample rate, language, and what recognition may expect to hear."""
        here = [t for t in (self.context.active_feeder_name, self.context.active_feeder) if t]
        return {
            "sample_rate": SAMPLE_RATE,
            "language": self.runtime.language(start.get("language")),
            "prompt": self.runtime.catalogue.prompt(here),
        }

    async def _relay(self, upstream: GridVoiceStream) -> None:
        up = asyncio.create_task(self._browser_to_upstream(upstream))
        down = asyncio.create_task(self._upstream_to_browser(upstream))
        try:
            done, _ = await asyncio.wait({up, down}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await _stop(up, down)  # also when this handler itself is cancelled (server shutdown)
        failure = next((t.exception() for t in done if not t.cancelled() and t.exception() is not None), None)
        if isinstance(failure, DependencyUnavailableError):
            code = failure.upstream_code if isinstance(failure, GridVoiceStreamError) else None
            log.warning("voice stream upstream failed", reason=failure.message, thread=self.thread_id)
            self._upstream_failed(code or self._refused)
            await self._fail("engine_unavailable", failure.message)
        elif failure is not None:
            log.error("voice stream failed", error=repr(failure))
            await self._fail("internal_error", "The voice stream failed")
        elif down in done or (up in done and up.result() == "flush_cap"):
            # Gridwright Voice finished (after stop), or the flush took too long: close the browser side too
            await self._close(CLOSE_NORMAL)

    async def _browser_to_upstream(self, upstream: GridVoiceStream) -> str:
        """Audio and control messages from the browser until it disconnects or, after ``stop``, until the flush
        ends. Returns ``"disconnected"`` or ``"flush_cap"`` (``STOP_FLUSH_S`` passed after ``stop``)."""
        while True:
            message = await self.ws.receive()
            if message["type"] == "websocket.disconnect":
                return "disconnected"
            data = message.get("bytes")
            if data is not None:
                self.ring.append(data)
                await upstream.send_audio(data)
                continue
            parsed = _json(message.get("text"))
            kind = parsed.get("type") if parsed else None
            if kind == "context":
                self._reported(parse_context(parsed.get("context") if parsed else None))
                self.mode = _mode(parsed.get("mode") if parsed else None, self.mode)
            elif kind == "speaking":
                self._speaking(parsed or {})
            elif kind in ("stop", "reset"):
                await upstream.send_json({"type": kind})
                if kind == "stop":
                    return await self._await_flush()
            else:
                await self._send(
                    {"type": "error", "code": "bad_message", "message": f"Unknown message {kind!r}"}
                )

    def _speaking(self, message: dict[str, Any]) -> None:
        """The browser began to read a text aloud, or went on with it (``played_ms`` of it were heard before), or stopped."""
        text, now = message.get("text"), self.ring.total_ms
        if isinstance(text, str) and text.strip():
            self.own.starts(text[:SPOKEN_MAX_CHARS], now, _number(message.get("played_ms")) or 0.0)
        else:
            self.own.stops(now)

    async def _await_flush(self) -> str:
        """After ``stop``: the other task relays the last finals until Gridwright Voice closes; this one only watches the
        browser (a disconnect ends the stream) and the cap. Audio after ``stop`` is dropped."""
        try:
            async with asyncio.timeout(STOP_FLUSH_S):
                while True:
                    message = await self.ws.receive()
                    if message["type"] == "websocket.disconnect":
                        return "disconnected"
                    parsed = _json(message.get("text"))
                    if parsed and parsed.get("type") == "context":
                        self._reported(parse_context(parsed.get("context")))
                        self.mode = _mode(parsed.get("mode"), self.mode)
        except TimeoutError:
            log.warning("voice stream flush cap reached", seconds=STOP_FLUSH_S, thread=self.thread_id)
            return "flush_cap"

    async def _upstream_to_browser(self, upstream: GridVoiceStream) -> None:
        async for event in upstream.events():
            kind = event.get("type")
            if kind == "ready":
                self._upstream_ready = True
            elif kind == "error" and not self._upstream_ready:
                self._refused = self._refused or str(event.get("code") or "error")
                self._log_refusal(str(event.get("code")), str(event.get("message") or ""))
            elif kind == "partial" and self.own.speaking and self.own.hears_itself(event.get("text")):
                continue
            elif kind == "speech_end":
                self._start_agent(event)  # the agent hears the audio while Whisper transcribes it
            elif kind == "final":
                # decided in its own task, so partials and the next speech_start are not held up; sent in order
                self._finals = asyncio.create_task(self._final(event, self._finals))
                continue
            await self._send(event)
        if self._finals is not None:
            await self._finals  # the last decisions go out before the browser socket is closed

    def _clip(self, start_ms: Any, end_ms: Any) -> bytes | None:
        """The utterance's audio as WAV, from the span Gridwright Voice gave; None without one or when gone."""
        start, end = _number(start_ms), _number(end_ms)
        if start is None or end is None or end <= start:
            return None
        pcm = self.ring.clip(start, end, pad_ms=CLIP_PAD_MS)
        return wav(pcm) if pcm else None

    def _start_agent(self, event: dict[str, Any]) -> None:
        if self.mode != "command":
            return
        if self._finals is not None and not self._finals.done():
            return  # what was said before is still being carried out: these words may build on it
        if self.own.over(_number(event.get("start_ms")), _number(event.get("end_ms"))):
            return  # the clip may have the app's own voice in it: the transcript tells whose words these are
        audio = self._clip(event.get("start_ms"), event.get("end_ms"))
        screen = self.screen
        task = self.runtime.start_agent(audio, screen, self.session) if audio else None
        if task is not None:
            utterance_id = str(event.get("utterance_id") or "")
            self._early[utterance_id] = task
            watcher = asyncio.create_task(self._apply_early(utterance_id, task, screen))
            self._watchers.add(watcher)
            watcher.add_done_callback(self._watchers.discard)

    async def _apply_early(
        self, utterance_id: str, task: asyncio.Task[Outcome], screen: ScreenContext
    ) -> None:
        """Send the agent's answer at once when it only changes the view and nothing said before is still open."""
        await asyncio.wait({task})
        if task.cancelled() or task.exception() is not None:
            return  # the final's decision deals with it
        decision = task.result().decision
        first = (
            next(iter(self._early), None) == utterance_id
        )  # else its final came first, or an earlier one is open
        if decision is None or not view_only(decision, screen) or not first or self.mode != "command":
            return
        if self._finals is not None and not self._finals.done():
            return
        self._applied[utterance_id] = (decision, screen)
        self._opens(decision)
        await self._send(
            {"type": "agent", "utterance_id": utterance_id, "decision": decision.model_dump(mode="json")}
        )

    async def _final(self, event: dict[str, Any], previous: asyncio.Task[None] | None) -> None:
        early = self._early.pop(str(event.get("utterance_id") or ""), None)
        applied, said_on = self._applied.pop(str(event.get("utterance_id") or ""), (None, None))
        text = units_written(str(event.get("text") or ""))
        heard = self.own.without(text, _number(event.get("start_ms")), _number(event.get("end_ms")))
        if heard != text:
            log.info("the app heard itself", chars=len(text), left=len(heard), thread=self.thread_id)
            text = heard
        confidence = {
            "avg_logprob": _number(event.get("avg_logprob")),
            "no_speech_prob": _number(event.get("no_speech_prob")),
        }
        try:
            if self.mode == "dictate":  # the browser types the words; only the dictation and stop words act
                if early is not None:
                    early.cancel()
                decision = await self.runtime.dictated(text, self.screen, **confidence)
            else:
                if previous is not None:  # utterances are carried out one after the other, as they were said
                    await asyncio.wait({previous})
                decision = await self.runtime.decide(
                    text,
                    said_on or self.screen,
                    early=early,
                    session=self.session,
                    applied=applied,
                    **confidence,
                )
                self._opens(decision)
        except Exception:
            log.exception("voice decision failed", thread=self.thread_id)
            decision = (
                VoiceDecision(kind="chat", tier=3, text=text, normalised=text, chat_text=text)
                if text.strip()
                else VoiceDecision(kind="none", text=text)
            )
        if previous is not None:
            with contextlib.suppress(Exception):
                await previous  # finals leave in utterance order
        await self._send({**event, "text": text, "decision": decision.model_dump(mode="json")})

    def _log_refusal(self, code: str, message: str) -> None:
        log.warning("grid voice refused the stream", code=code, message=message, thread=self.thread_id)

    def _upstream_failed(self, code: str | None) -> None:
        """After ``unauthorised`` / ``busy`` the status says ``browser`` for a while; otherwise check again."""
        if code:
            self.runtime.remember_stream_error(code)
        else:
            self.runtime.forget_status()

    async def _receive_start(self) -> dict[str, Any] | None:
        try:
            message = await asyncio.wait_for(self.ws.receive(), timeout=START_TIMEOUT_S)
        except TimeoutError:
            await self._fail("bad_request", f"No start message within {START_TIMEOUT_S:.0f} s", CLOSE_POLICY)
            return None
        if message["type"] == "websocket.disconnect":
            return None
        parsed = _json(message.get("text"))
        if not parsed or parsed.get("type") != "start":
            await self._fail("bad_request", "The first message must be {'type': 'start', ...}", CLOSE_POLICY)
            return None
        return parsed

    @property
    def _open(self) -> bool:
        return (
            self.ws.application_state == WebSocketState.CONNECTED
            and self.ws.client_state == WebSocketState.CONNECTED
        )

    async def _send(self, event: dict[str, Any]) -> None:
        if not self._open:
            return
        async with self._send_lock:
            await self.ws.send_json(event)

    async def _fail(self, code: str, message: str, close_code: int = CLOSE_TRY_AGAIN) -> None:
        with contextlib.suppress(Exception):
            await self._send({"type": "error", "code": code, "message": message})
        await self._close(close_code)

    async def _close(self, code: int) -> None:
        if self._open:
            with contextlib.suppress(Exception):
                await self.ws.close(code=code)


def _mode(value: Any, current: str) -> str:
    """The voice mode the browser says it is in (``start`` / ``context`` messages); anything else keeps the mode."""
    return value if isinstance(value, str) and value in MODES else current


def _id(value: Any) -> str | None:
    """A thread or session id of the ``start`` message."""
    return value[:64] if isinstance(value, str) and value else None


def _number(value: Any) -> float | None:
    """A confidence field of a ``final``: a number, or ``None`` (absent, null, or not a number)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _json(text: str | None) -> dict[str, Any] | None:
    if not text or len(text) > MAX_TEXT_MESSAGE:
        return None
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


async def _stop(*tasks: asyncio.Task[Any]) -> None:
    """Cancel the tasks still running and wait for them. ``asyncio.wait`` (unlike ``gather``) never raises the
    tasks' own CancelledError in the caller, so a cancellation of the caller stays recognisable as its own."""
    running = [t for t in tasks if not t.done()]
    for task in running:
        task.cancel()
    if running:
        await asyncio.wait(running)
