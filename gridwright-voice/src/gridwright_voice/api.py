"""HTTP and WebSocket API (``docs/api.md``).

``create_app`` takes the engines and the VAD factory as arguments so the tests run the real app with fakes. Nothing here
knows about grids: the vocabulary bias and the text to speak arrive in each request.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

import numpy as np
from fastapi import Depends, FastAPI, File, Form, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.websockets import WebSocketState

from gridwright_voice import __version__
from gridwright_voice.audio import decode_file, float32_to_pcm16le, wav_file
from gridwright_voice.config import Settings, get_settings, whisper_language
from gridwright_voice.errors import (
    Busy,
    EngineUnavailable,
    InvalidRequest,
    PayloadTooLarge,
    ProtocolError,
    Unauthorised,
    VoiceError,
)
from gridwright_voice.events import ResetMessage, StartMessage, StopMessage, parse_client_message
from gridwright_voice.hub import HUB_MODELS, locate
from gridwright_voice.logging import configure_logging, get_logger
from gridwright_voice.session import StreamSession
from gridwright_voice.stt import (
    FasterWhisperStt,
    SpeechToText,
    SttRunner,
    available_models,
    cpu_threads,
    faster_whisper_installed,
    model_cached,
    options_for,
)
from gridwright_voice.tts import SPEECH_RATE, SpeechOptions, SupertonicTts, TextToSpeech, TtsRunner, language_of
from gridwright_voice.turn import SmartTurn, TurnDetector
from gridwright_voice.vad import VadFactory, make_vad_factory

log = get_logger("gridwright_voice.api")

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # the OpenAI limit
START_TIMEOUT_S = 10.0
RESPONSE_FORMATS = ("json", "text", "verbose_json")
MAX_SPOKEN_CHARS = 4096  # the OpenAI limit


class SpeechRequest(BaseModel):
    """``POST /v1/audio/speech``, as OpenAI has it; ``language`` is ours. ``model`` is accepted for OpenAI clients."""

    input: str = Field(min_length=1, max_length=MAX_SPOKEN_CHARS)
    model: str | None = None
    voice: str | None = None
    response_format: Literal["wav", "pcm"] = "wav"
    speed: float | None = Field(default=None, ge=0.7, le=2.0)
    language: str | None = None


def _language_codes() -> set[str]:
    try:
        from faster_whisper.tokenizer import _LANGUAGE_CODES
    except ImportError:
        return {"en", "hi"}
    return set(_LANGUAGE_CODES)


def create_app(
    settings: Settings | None = None,
    stt: SpeechToText | None = None,
    vad_factory: VadFactory | None = None,
    runner: SttRunner | None = None,
    turns: TurnDetector | None = None,
    tts: TextToSpeech | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    real = stt is None  # a test that brings its own engine gets no model it did not ask for

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.log_level, settings.log_json)
        engine = stt
        if engine is None and faster_whisper_installed():
            engine = FasterWhisperStt(settings)
        app.state.stt = engine
        app.state.runner = runner or SttRunner(settings.stt_workers)
        if vad_factory is not None:
            app.state.vad_factory, app.state.vad_name = vad_factory, getattr(vad_factory(), "name", "custom")
        else:
            app.state.vad_factory, app.state.vad_name = make_vad_factory(settings.vad, settings.energy_threshold_db)
        app.state.sessions = 0
        app.state.load_error = None
        app.state.turns = turns
        voice = tts
        if voice is None and real and settings.tts == "auto" and faster_whisper_installed():
            voice = SupertonicTts(
                settings.models_dir, steps=settings.tts_steps, threads=cpu_threads(settings.cpu_threads)
            )
        app.state.voice = TtsRunner(voice)
        if engine is None:
            log.warning("no_engine", hint="install the 'stt' extra")
        elif settings.preload:
            try:
                await app.state.runner.load(engine)
                warm_ms = await app.state.runner.warm_up(engine, whisper_language(settings.language))
                log.info("warmed_up", inference_ms=round(warm_ms), partials=warm_ms <= settings.partial_interval_ms)
            except VoiceError as exc:
                app.state.load_error = exc.message
                log.error("model_load_failed", error=exc.message)
        detecting = None
        if turns is None and real and settings.turn_detection == "auto" and faster_whisper_installed():
            detecting = asyncio.create_task(_load_turns(app, SmartTurn(settings.models_dir)))
        log.info(
            "ready",
            model=engine.model_name if engine else None,
            device=engine.device if engine else None,
            vad=app.state.vad_name,
            voice=app.state.voice.state,
            port=settings.port,
        )
        yield
        if detecting is not None:
            detecting.cancel()
        app.state.voice.shutdown()
        app.state.runner.shutdown()

    app = FastAPI(title="Gridwright Voice", version=__version__, lifespan=lifespan)

    @app.exception_handler(VoiceError)
    async def _voice_error(_: Request, exc: VoiceError) -> JSONResponse:
        return JSONResponse(exc.to_dict(), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Same error body as every other failure, so clients parse one shape.
        details = [{"loc": list(e.get("loc", ())), "msg": e.get("msg", "")} for e in exc.errors()]
        return JSONResponse(InvalidRequest("Invalid request", details).to_dict(), status_code=422)

    def authorised(key: str | None) -> bool:
        if not settings.api_key:
            return True
        return key is not None and secrets.compare_digest(key.encode(), settings.api_key.encode())

    def request_key(request: Request) -> str | None:
        return request.headers.get("x-api-key") or request.query_params.get("api_key")

    def auth(request: Request) -> None:
        if not authorised(request_key(request)):
            raise Unauthorised("Missing or wrong X-API-Key")

    def auth_state(key: str | None) -> str:
        """``/health``'s verdict on a key it was given, so the main app can tell a wrong key from a down service."""
        if not settings.api_key:
            return "not_required"
        return "ok" if authorised(key) else "invalid"

    deps = [Depends(auth)]

    async def engine_for(app_: Any) -> SpeechToText:
        """The loaded engine; loads it on first use when ``preload`` is off or the preload failed."""
        engine: SpeechToText | None = app_.state.stt
        if engine is None:
            raise EngineUnavailable("No speech engine: install the 'stt' extra (faster-whisper)")
        if not engine.loaded:
            try:
                await app_.state.runner.load(engine)
            except EngineUnavailable as exc:
                app_.state.load_error = exc.message
                raise
            app_.state.load_error = None
        return engine

    @app.get("/health")
    async def health(request: Request) -> dict[str, Any]:
        # Never rejected: a start script or the main app's status check must get an answer with a wrong key too.
        # The key, when one is sent, is only judged (``auth``).
        state = request.app.state
        engine: SpeechToText | None = state.stt
        runner: SttRunner = state.runner
        ok = engine is not None and state.load_error is None
        partials = settings.partial_interval_ms > 0 and runner.keeps_up(settings.partial_interval_ms)
        return {
            "status": "ok" if ok else "degraded",
            "version": __version__,
            "model": engine.model_name if engine else None,
            "device": engine.device if engine else None,
            "compute_type": engine.compute_type if engine else None,
            "loaded": bool(engine and engine.loaded),
            "auth": auth_state(request_key(request)),
            "vad": state.vad_name,
            "turn_detection": state.turns.name if state.turns is not None else None,
            "voice": _voice_health(state.voice, settings),
            "language": settings.language,
            "inference_ms": round(runner.recent_ms) if runner.recent_ms is not None else None,
            "partials": partials,
            "sessions": state.sessions,
            "max_sessions": settings.max_sessions,
            "error": state.load_error,
        }

    @app.get("/v1/models", dependencies=deps)
    async def models(request: Request) -> dict[str, Any]:
        engine: SpeechToText | None = request.app.state.stt
        active = engine.model_name if engine else None
        names = available_models()
        if active and active not in names:
            names.insert(0, active)
        data = [
            {
                "id": name,
                "object": "model",
                "owned_by": "gridwright_voice",
                "active": name == active,
                "loaded": bool(engine and name == active and engine.loaded),
                "cached": await asyncio.to_thread(model_cached, name, settings.models_dir),
            }
            for name in names
        ]
        state = request.app.state
        in_use = {
            state.turns.name if state.turns is not None else None: True,
            state.voice.engine.name if state.voice.engine is not None else None: state.voice.state == "ready",
        }
        for name, small in HUB_MODELS.items():
            data.append(
                {
                    "id": name,
                    "object": "model",
                    "owned_by": "gridwright_voice",
                    "active": name in in_use,
                    "loaded": in_use.get(name, False),
                    "cached": await asyncio.to_thread(locate, small, settings.models_dir) is not None,
                }
            )
        return {"object": "list", "data": data}

    @app.post("/v1/audio/transcriptions", dependencies=deps, response_model=None)
    async def transcriptions(
        request: Request,
        file: Annotated[UploadFile, File()],
        model: Annotated[str | None, Form()] = None,
        language: Annotated[str | None, Form()] = None,
        prompt: Annotated[str | None, Form()] = None,
        response_format: Annotated[str, Form()] = "json",
        temperature: Annotated[float | None, Form()] = None,
        hotwords: Annotated[str | None, Form()] = None,
    ) -> Response | dict[str, Any]:
        # model and temperature are accepted for OpenAI clients; one model runs (GET /v1/models), decoding is fixed.
        del model, temperature
        if response_format not in RESPONSE_FORMATS:
            raise InvalidRequest(f"response_format must be one of {', '.join(RESPONSE_FORMATS)}")
        if language and language != "auto" and language not in _language_codes():
            raise InvalidRequest(f"Unknown language {language!r}")
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise PayloadTooLarge(f"The file is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
        if not data:
            raise InvalidRequest("The file is empty")
        audio = await asyncio.to_thread(decode_file, data)
        engine = await engine_for(request.app)
        words = [w for w in (hotwords or "").split(",") if w.strip()]
        options = options_for(settings, language, prompt, words)
        result = await request.app.state.runner.run(engine, audio, options)
        if response_format == "text":
            return PlainTextResponse(result.text)
        if response_format == "json":
            return {"text": result.text}
        return {
            "task": "transcribe",
            "language": result.language,
            "duration": result.duration_s,
            "text": result.text,
            "segments": [
                {
                    "id": i,
                    "start": s.start,
                    "end": s.end,
                    "text": s.text,
                    "avg_logprob": round(s.avg_logprob, 4),
                    "no_speech_prob": round(s.no_speech_prob, 4),
                    "compression_ratio": round(s.compression_ratio, 4),
                }
                for i, s in enumerate(result.segments)
            ],
            "model": engine.model_name,
            "latency_ms": result.inference_ms,
        }

    @app.post("/v1/audio/speech", dependencies=deps, response_model=None)
    async def speech(request: Request, body: SpeechRequest) -> Response:
        runner: TtsRunner = request.app.state.voice
        engine = await runner.ready()
        voice = body.voice or (settings.tts_voice if settings.tts_voice in engine.voices else engine.voices[0])
        if voice not in engine.voices:
            raise InvalidRequest(f"There is no voice {voice!r}: {', '.join(engine.voices)}")
        options = SpeechOptions(voice, body.speed or settings.tts_speed, body.language or language_of(body.input))
        spoken = runner.speak(body.input, options)
        first = await anext(spoken, None)  # before the answer starts, so that a failure still has a status
        if first is None:
            raise InvalidRequest("There is nothing to say in the text")
        headers = {"X-Sample-Rate": str(SPEECH_RATE)}
        if body.response_format == "pcm":

            async def pcm() -> AsyncIterator[bytes]:
                yield float32_to_pcm16le(first)
                async for part in spoken:
                    yield float32_to_pcm16le(part)

            return StreamingResponse(pcm(), media_type="audio/pcm", headers=headers)
        whole = [first, *[part async for part in spoken]]
        return Response(wav_file(np.concatenate(whole), SPEECH_RATE), media_type="audio/wav", headers=headers)

    @app.websocket("/v1/stream")
    async def stream(ws: WebSocket, api_key: str | None = Query(default=None)) -> None:
        await ws.accept()
        lock = asyncio.Lock()

        async def emit(event: dict[str, Any]) -> None:
            if ws.application_state != WebSocketState.CONNECTED:
                return
            async with lock:
                await ws.send_json(event)

        async def fail(exc: VoiceError) -> None:
            # Warning, not info: a refused stream (wrong key, busy, no engine) is otherwise invisible in the log
            # and the main app only sees a closed socket.
            log.warning("stream_failed", code=exc.code, message=exc.message, close_code=exc.close_code)
            with contextlib.suppress(Exception):
                await emit(exc.to_event())
                await ws.close(code=exc.close_code)

        if not authorised(ws.headers.get("x-api-key") or api_key):
            await fail(Unauthorised("Missing or wrong X-API-Key"))
            return
        if ws.app.state.sessions >= settings.max_sessions:
            await fail(Busy(f"All {settings.max_sessions} speech sessions are in use"))
            return
        ws.app.state.sessions += 1
        session: StreamSession | None = None
        try:
            start = await _receive_start(ws)
            engine = await engine_for(ws.app)
            session = StreamSession(
                start=start,
                settings=settings,
                stt=engine,
                runner=ws.app.state.runner,
                vad=ws.app.state.vad_factory(),
                emit=emit,
                turns=ws.app.state.turns,
            )
            await emit(session.ready_event())
            log.info("stream_open", session_id=session.session_id, sample_rate=session.sample_rate)
            await _pump(ws, session, emit)
        except WebSocketDisconnect:
            pass
        except VoiceError as exc:
            await fail(exc)
        finally:
            ws.app.state.sessions -= 1
            if session is not None:
                await session.close()
                log.info("stream_closed", session_id=session.session_id)

    return app


async def _load_turns(app: FastAPI, detector: TurnDetector) -> None:
    """Streams use the detector once it is there; without it an utterance ends after ``silence_ms``, as before."""
    try:
        await asyncio.to_thread(detector.load)
        app.state.turns = detector
    except VoiceError as exc:
        log.warning("no_turn_detection", error=exc.message)


def _voice_health(voice: TtsRunner, settings: Settings) -> dict[str, Any]:
    return {
        "model": voice.engine.name if voice.engine is not None else None,
        "state": voice.state,
        "name": settings.tts_voice if voice.engine is not None else None,
        "error": voice.error,
    }


async def _receive_start(ws: WebSocket) -> StartMessage:
    try:
        message = await asyncio.wait_for(ws.receive(), timeout=START_TIMEOUT_S)
    except TimeoutError as exc:
        raise ProtocolError(f"No start message within {START_TIMEOUT_S:.0f} s") from exc
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(code=message.get("code", 1000))
    text = message.get("text")
    if text is None:
        raise ProtocolError("The first message must be the JSON start message, not audio")
    parsed = parse_client_message(_json(text))
    if not isinstance(parsed, StartMessage):
        raise ProtocolError("The first message must be {'type': 'start', ...}")
    return parsed


async def _pump(ws: WebSocket, session: StreamSession, emit: Any) -> None:
    """Audio and control messages until ``stop`` or the client goes away."""
    while True:
        message = await ws.receive()
        if message["type"] == "websocket.disconnect":
            return
        data = message.get("bytes")
        if data is not None:
            await session.feed(data)
            continue
        try:
            parsed = parse_client_message(_json(message.get("text") or ""))
        except VoiceError as exc:  # a bad control message is reported; the stream goes on
            await emit(exc.to_event())
            continue
        if isinstance(parsed, StopMessage):
            await session.stop()
            await ws.close(code=1000)
            return
        if isinstance(parsed, ResetMessage):
            await session.reset()
        else:
            await emit(ProtocolError("The stream has already started").to_event())


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProtocolError("A text message must be JSON") from exc
