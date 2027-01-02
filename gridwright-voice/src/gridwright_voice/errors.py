"""Errors with a stable code. The HTTP API maps them to statuses; the stream sends the same code in ``error`` events,
so the main app can switch to Web Speech on ``engine_unavailable`` without parsing messages."""

from __future__ import annotations

from typing import Any


class VoiceError(Exception):
    code = "voice_error"
    status = 400
    # WebSocket close code used when the error ends a stream (1011 = server error).
    close_code = 1011

    def __init__(self, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"error": self.code, "message": self.message}
        if self.details is not None:
            out["details"] = self.details
        return out

    def to_event(self) -> dict[str, Any]:
        return {"type": "error", "code": self.code, "message": self.message}


class InvalidRequest(VoiceError):
    code = "invalid_request"
    status = 422
    close_code = 1008


class ProtocolError(VoiceError):
    """A stream message out of order or of an unknown type."""

    code = "protocol_error"
    status = 400
    close_code = 1002


class BadAudio(VoiceError):
    code = "bad_audio"
    status = 400
    close_code = 1003


class PayloadTooLarge(VoiceError):
    code = "too_large"
    status = 413
    close_code = 1009


class Unauthorised(VoiceError):
    code = "unauthorised"
    status = 401
    close_code = 1008


class Busy(VoiceError):
    code = "busy"
    status = 503
    close_code = 1013


class EngineUnavailable(VoiceError):
    """The speech engine is not installed, or the model failed to load."""

    code = "engine_unavailable"
    status = 503
    close_code = 1013


class TranscriptionFailed(VoiceError):
    code = "transcription_failed"
    status = 500
    close_code = 1011


class SpeechFailed(VoiceError):
    """A text could not be spoken. HTTP only: the stream has no spoken audio."""

    code = "speech_failed"
    status = 500
