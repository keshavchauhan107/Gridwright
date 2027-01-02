"""Client of the Gridwright Voice service (``gridwright-voice/``, ``gridwright-voice serve``): speech to text for voice
control, and text to speech for the replies.

Gridwright Voice only does speech (docs/voice-control.md section 3): this client checks its health, opens its streaming
WebSocket (``WS /v1/stream``, contract ``gridwright-voice/docs/contracts/stream-events.schema.json``) and has it read a
text aloud (``POST /v1/audio/speech``). What a sentence means, and what the app answers, is decided in this app
(``gridwright.voice``).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.core.logging import get_logger

log = get_logger(__name__)
HEALTH_TIMEOUT_S = 1.5  # the whole health check, connection included
STREAM_PATH = "/v1/stream"
MAX_EVENT_BYTES = 256 * 1024  # events are small JSON objects
REFUSAL_WAIT_S = 1.0  # reading the service's error event after it closed a stream at once
SPEECH_TIMEOUT_S = (
    20.0  # to the first sound, and between two sentences: the voice may still have to be loaded
)
SPEECH_RATE = 24_000  # of ``pcm``, unless the service says otherwise


def health_http_client(base_url: str | None) -> httpx.AsyncClient:
    """The HTTP client for ``/health``, meant to be created once and reused (``VoiceRuntime`` keeps one).

    ``trust_env=False``: ``HTTP(S)_PROXY`` and the Windows proxy settings are ignored, as on the stream, because the
    service is local or on the LAN. A plain ``http://`` URL needs no TLS, so no certificate store is loaded
    (``verify=True`` costs about 0.3-1 s per client on Windows).
    """
    plain = (base_url or "").startswith("http://")
    return httpx.AsyncClient(timeout=HEALTH_TIMEOUT_S, trust_env=False, verify=not plain)


@dataclass(frozen=True)
class SpokenAudio:
    """16-bit mono samples, as they come in."""

    sample_rate: int
    chunks: AsyncIterator[bytes]


class GridVoiceStreamError(DependencyUnavailableError):
    """The Gridwright Voice stream failed. ``upstream_code`` is the code of the service's ``error`` event before
    ``ready`` (``unauthorised``, ``busy``, ``engine_unavailable`` ...), ``close_code`` the WebSocket close code."""

    def __init__(
        self, message: str, *, upstream_code: str | None = None, close_code: int | None = None
    ) -> None:
        super().__init__(message)
        self.upstream_code = upstream_code
        self.close_code = close_code


class GridVoiceStream:
    """One open speech stream: send the audio and control messages up, read the events down."""

    def __init__(self, connection: ClientConnection) -> None:
        self._connection = connection
        self.ready = False
        self.refusal: tuple[str, str] | None = None  # (code, message) of an error event before ``ready``

    async def send_json(self, message: dict[str, Any]) -> None:
        try:
            await self._connection.send(json.dumps(message))
        except ConnectionClosed as exc:
            raise self._failure("closed") from exc

    async def send_audio(self, data: bytes) -> None:
        try:
            await self._connection.send(data)
        except ConnectionClosed as exc:
            raise self._failure("closed") from exc

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        """The service's events until it closes the stream (after ``stop``); a broken connection, or one that
        closes before ``ready``, raises :class:`GridVoiceStreamError`."""
        try:
            async for raw in self._connection:
                if isinstance(raw, bytes):
                    continue  # the service sends no binary frames
                try:
                    event = json.loads(raw)
                except json.JSONDecodeError:
                    log.warning("grid voice sent invalid JSON", text=raw[:200])
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "ready":
                    self.ready = True
                elif event.get("type") == "error" and not self.ready and self.refusal is None:
                    self.refusal = (str(event.get("code") or "error"), str(event.get("message") or ""))
                yield event
        except ConnectionClosed as exc:  # not a normal close (1000 / 1001 end the loop quietly)
            raise self._failure("broke off") from exc
        if not self.ready:
            raise self._failure("closed before it was ready")

    async def refusal_after(self, failure: GridVoiceStreamError) -> GridVoiceStreamError:
        """After a send failed on a stream the service closed at once: its ``error`` event, if one arrived."""
        try:
            async with asyncio.timeout(REFUSAL_WAIT_S):
                async for _ in self.events():
                    pass
        except GridVoiceStreamError as exc:
            return exc
        except TimeoutError:
            pass
        return failure

    def _failure(self, what: str) -> GridVoiceStreamError:
        close_code = self._connection.close_code
        reason = self._connection.close_reason
        closed = (
            "no close code"
            if close_code is None
            else f"close code {close_code}" + (f": {reason}" if reason else "")
        )
        if self.refusal is not None:
            code, message = self.refusal
            text = (
                f"Gridwright Voice refused the stream: {code}"
                + (f" ({message})" if message else "")
                + f"; {closed}"
            )
            return GridVoiceStreamError(text, upstream_code=code, close_code=close_code)
        return GridVoiceStreamError(f"The Gridwright Voice stream {what} ({closed})", close_code=close_code)

    async def close(self) -> None:
        try:
            await self._connection.close()
        except Exception:  # closing a broken connection must never fail the caller
            log.debug("grid voice close failed", exc_info=True)


class GridVoiceClient:
    def __init__(self, settings: Settings, http: httpx.AsyncClient | None = None) -> None:
        if not settings.voice_url:
            raise DependencyUnavailableError(
                "The Gridwright Voice service is not configured (set GRIDWRIGHT_VOICE_URL, e.g. http://localhost:8096)"
            )
        self.base = settings.voice_url.rstrip("/")
        key = settings.voice_api_key.get_secret_value() if settings.voice_api_key else None
        self.headers = {"X-API-Key": key} if key else {}
        self.open_timeout = settings.voice_timeout_seconds
        self.http = http  # shared client for /health (VoiceRuntime); None = a client for this one call

    @property
    def stream_url(self) -> str:
        if self.base.startswith("https://"):
            return "wss://" + self.base.removeprefix("https://") + STREAM_PATH
        if self.base.startswith("http://"):
            return "ws://" + self.base.removeprefix("http://") + STREAM_PATH
        return self.base + STREAM_PATH  # already ws:// or wss://

    async def health(self, wait_s: float = HEALTH_TIMEOUT_S) -> dict[str, Any]:
        """``GET /health`` with the configured key: ``status`` (ok or degraded), ``loaded``, ``auth`` (not_required,
        ok or invalid), ``model``, ``device``, ``language``, ``sessions``. ``wait_s`` caps the whole call."""
        try:
            if self.http is not None:
                response = await asyncio.wait_for(self._get_health(self.http), wait_s)
            else:
                async with health_http_client(self.base) as client:
                    response = await asyncio.wait_for(self._get_health(client), wait_s)
        except (httpx.HTTPError, TimeoutError) as exc:
            raise DependencyUnavailableError(
                f"The Gridwright Voice service is not reachable at {self.base}"
            ) from exc
        if response.status_code != 200:
            raise DependencyUnavailableError(f"Gridwright Voice health check answered {response.status_code}")
        try:
            body = response.json()
        except ValueError as exc:
            raise DependencyUnavailableError("Gridwright Voice health check answered no JSON") from exc
        return body if isinstance(body, dict) else {}

    async def speech(self, text: str) -> SpokenAudio:
        """``POST /v1/audio/speech``: the text read aloud. Raises when the service is not there or has no voice."""
        client = self.http or health_http_client(self.base)
        request = client.build_request(
            "POST",
            f"{self.base}/v1/audio/speech",
            json={"input": text, "response_format": "pcm"},
            headers=self.headers,
            timeout=httpx.Timeout(SPEECH_TIMEOUT_S, connect=HEALTH_TIMEOUT_S),
        )

        async def close(response: httpx.Response | None = None) -> None:
            if response is not None:
                await response.aclose()
            if self.http is None:
                await client.aclose()

        try:
            response = await client.send(request, stream=True)
        except httpx.HTTPError as exc:
            await close()
            raise DependencyUnavailableError(f"The voice is not reachable at {self.base}") from exc
        if response.status_code != 200:
            detail = (await response.aread()).decode("utf-8", "replace")[:200]
            await close(response)
            raise DependencyUnavailableError(
                f"No voice: Gridwright Voice answered {response.status_code} {detail}"
            )

        async def chunks() -> AsyncIterator[bytes]:
            try:
                async for chunk in response.aiter_bytes():
                    yield chunk
            except httpx.HTTPError:  # the rest of the sentence is missing: nothing to be done about it
                log.warning("the voice broke off", exc_info=True)
            finally:  # also when the browser has stopped listening: the service then makes no further sentence
                await close(response)

        rate = response.headers.get("x-sample-rate", "")
        return SpokenAudio(int(rate) if rate.isdigit() else SPEECH_RATE, chunks())

    async def _get_health(self, client: httpx.AsyncClient) -> httpx.Response:
        return await client.get(f"{self.base}/health", headers=self.headers)

    async def open_stream(self, start: dict[str, Any]) -> GridVoiceStream:
        """Connect to ``WS /v1/stream`` and send the ``start`` message (sample rate, language, prompt)."""
        try:
            connection = await connect(
                self.stream_url,
                additional_headers=self.headers,
                open_timeout=self.open_timeout,
                proxy=None,  # the service is local or on the LAN; never route it through a system proxy
                max_size=MAX_EVENT_BYTES,
                compression=None,  # PCM audio does not compress well, and it costs CPU per frame
            )
        except Exception as exc:
            # refused, timed out, bad handshake or URL: the browser falls back either way
            raise DependencyUnavailableError(
                f"The Gridwright Voice stream is not reachable at {self.stream_url}"
            ) from exc
        stream = GridVoiceStream(connection)
        try:
            await stream.send_json({"type": "start", **start})
        except GridVoiceStreamError as exc:
            # The service closed at once (a wrong key, all sessions busy): say why when its error event arrived.
            failure = await stream.refusal_after(exc)
            await stream.close()
            raise failure from exc
        return stream
