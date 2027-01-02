"""Voice control (docs/voice-control.md): engine status, the command help, routing a transcript, and the speech
stream proxied to the Gridwright Voice service so the browser talks only to this app."""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, WebSocket
from fastapi.responses import StreamingResponse

from gridwright.api.deps import ServicesDep
from gridwright.api.security import API_KEY_HEADER
from gridwright.voice.aloud import gist
from gridwright.voice.models import GistRequest, LookRequest, RouteRequest, SpeakRequest, VoiceDecision
from gridwright.voice.runtime import voice_runtime
from gridwright.voice.stream import CLOSE_POLICY, CLOSE_TRY_AGAIN, VoiceStreamProxy

router = APIRouter(prefix="/voice", tags=["voice"])


@router.get("/status")
async def status(services: ServicesDep) -> dict[str, Any]:
    """Which speech engine to use: ``gridwright-voice`` (the service answers) or ``browser`` (Web Speech API).

    ``{engine, configured, reachable, model, language, error, camera, replies}``; ``error`` says why a reachable service
    is not used (``loading``, ``unauthorised``, ``busy``, or the health status), ``camera`` whether the browser may offer
    its camera, ``replies`` whether it may read the replies aloud. The health check is cached for about 10 s (2 s while the
    service loads its model).
    """
    runtime = voice_runtime(services)
    runtime.warm()  # load the feeder names now, in the background, so the first utterance does not wait for them
    return await runtime.status()


@router.get("/commands")
async def commands(services: ServicesDep) -> dict[str, Any]:
    """The spoken commands for the "What can I say?" help: id, kind, examples and the spoken confirmation."""
    runtime = voice_runtime(services)
    return {"version": runtime.catalogue.version, "commands": runtime.help()}


@router.post("/route", response_model=VoiceDecision)
async def route(services: ServicesDep, body: RouteRequest) -> VoiceDecision:
    """Decide what a final transcript means on the current screen (used with the browser's own speech API).

    With ``no_speech_prob`` / ``avg_logprob`` the confidence gate applies (docs/voice-control.md section 6)."""
    return await voice_runtime(services).route(
        body.text,
        body.context,
        avg_logprob=body.avg_logprob,
        no_speech_prob=body.no_speech_prob,
        thread_id=body.thread_id,
        session_id=body.session_id,
        mode=body.mode,
        speaking=body.speaking,
    )


@router.post("/look", response_model=VoiceDecision)
async def look(services: ServicesDep, body: LookRequest) -> VoiceDecision:
    """The rest of a decision that asked for a picture (``look``), now that there is one."""
    return await voice_runtime(services).look(
        body.look, body.image, body.context, thread_id=body.thread_id, session_id=body.session_id
    )


@router.post("/speak", response_class=StreamingResponse)
async def speak(services: ServicesDep, body: SpeakRequest) -> StreamingResponse:
    """A reply read aloud: 16-bit mono samples (``audio/pcm``, their rate in ``X-Sample-Rate``), sentence by sentence as
    they are made. 503 when the speech service has no voice (yet): the browser then reads with its own."""
    audio = await voice_runtime(services).speak(body.text)
    return StreamingResponse(
        audio.chunks, media_type="audio/pcm", headers={"X-Sample-Rate": str(audio.sample_rate)}
    )


@router.post("/gist")
async def gist_of(services: ServicesDep, body: GistRequest) -> dict[str, str]:
    """``{speak}``: what to read aloud of a chat answer, or nothing."""
    router = await voice_runtime(services).ready()
    return {"speak": gist(router.feeders.named(body.text))}


@router.websocket("/stream")
async def stream(websocket: WebSocket) -> None:
    """Speech stream: audio up to Gridwright Voice, its events down, ``final`` with the router's ``decision``."""
    services = getattr(websocket.app.state, "services", None)
    settings = websocket.app.state.settings
    keys = [k.get_secret_value() for k in settings.api_keys]
    supplied = websocket.headers.get(API_KEY_HEADER) or websocket.query_params.get("api_key") or ""
    if keys and not any(hmac.compare_digest(supplied, k) for k in keys):
        await websocket.close(code=CLOSE_POLICY)  # the HTTP middleware does not see WebSockets
        return
    await websocket.accept()
    if services is None:
        await websocket.send_json(
            {"type": "error", "code": "unavailable", "message": "Application is still starting"}
        )
        await websocket.close(code=CLOSE_TRY_AGAIN)
        return
    await VoiceStreamProxy(websocket, voice_runtime(services)).run()
