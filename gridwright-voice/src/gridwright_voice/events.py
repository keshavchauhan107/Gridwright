"""The ``WS /v1/stream`` messages (``docs/contracts/stream-events.schema.json``, design section 7.2).

Typed models keep the code honest; the JSON Schema is the contract with the main app, and a contract test validates
every event the service emits against it.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from gridwright_voice.errors import InvalidRequest, ProtocolError

# Wire limits (the schema's). The engine uses fewer: Whisper's prompt budget is 223 tokens, see stt.MAX_HOTWORDS.
PROMPT_MAX_CHARS = 2000
HOTWORDS_MAX_ITEMS = 200
HOTWORD_MAX_CHARS = 64


class _Client(BaseModel):
    # Unknown fields are ignored so the main app can send more without breaking older services.
    model_config = ConfigDict(extra="ignore")


class StartMessage(_Client):
    type: Literal["start"]
    sample_rate: int | None = Field(default=None, ge=8000, le=48000)  # None: GRIDWRIGHT_VOICE_SAMPLE_RATE
    language: Literal["en", "hi", "auto"] | None = None
    prompt: str | None = Field(default=None, max_length=PROMPT_MAX_CHARS)
    hotwords: list[str] = Field(default_factory=list, max_length=HOTWORDS_MAX_ITEMS)


class StopMessage(_Client):
    type: Literal["stop"]


class ResetMessage(_Client):
    type: Literal["reset"]


ClientMessage = StartMessage | StopMessage | ResetMessage
_CLIENT_TYPES: dict[str, type[_Client]] = {"start": StartMessage, "stop": StopMessage, "reset": ResetMessage}


def parse_client_message(data: Any) -> ClientMessage:
    """A decoded text frame to a typed message.

    Raises ``ProtocolError`` for an unknown type and ``InvalidRequest`` for bad fields.
    """
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        raise ProtocolError("A text message must be a JSON object with a 'type'")
    model = _CLIENT_TYPES.get(data["type"])
    if model is None:
        raise ProtocolError(f"Unknown message type {data['type']!r}; expected start, stop or reset")
    try:
        msg = model.model_validate(data)
    except ValidationError as exc:
        raise InvalidRequest(
            f"Invalid {data['type']} message", exc.errors(include_url=False, include_context=False)
        ) from exc
    if isinstance(msg, StartMessage):
        msg.hotwords = [h[:HOTWORD_MAX_CHARS] for h in msg.hotwords]
    return msg  # type: ignore[return-value]


class _Event(BaseModel):
    model_config = ConfigDict(extra="forbid")

    def wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class ReadyEvent(_Event):
    type: Literal["ready"] = "ready"
    session_id: str
    model: str
    device: str
    language: str
    sample_rate: int


class SpeechStartEvent(_Event):
    type: Literal["speech_start"] = "speech_start"
    utterance_id: str
    at_ms: int


class PartialEvent(_Event):
    type: Literal["partial"] = "partial"
    utterance_id: str
    text: str


class SpeechEndEvent(_Event):
    """The end of an utterance was detected; its final (or an error) follows once transcribed.

    ``start_ms`` / ``end_ms``: where the utterance audio lies on the stream's audio clock, so a client that keeps the
    audio it sent can cut out the very samples the engine transcribes (the main app's voice agent hears them)."""

    type: Literal["speech_end"] = "speech_end"
    utterance_id: str
    start_ms: int
    end_ms: int


class FinalEvent(_Event):
    type: Literal["final"] = "final"
    utterance_id: str
    text: str
    language: str
    audio_ms: int
    latency_ms: int
    avg_logprob: float | None
    no_speech_prob: float | None
    start_ms: int
    end_ms: int


class ErrorEvent(_Event):
    type: Literal["error"] = "error"
    code: str
    message: str
