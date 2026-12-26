"""The voice decision contract (docs/voice-control.md section 6)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from gridwright.voice.context import ScreenContext

DecisionKind = Literal["ui", "chat", "control", "dictate", "none"]
ControlName = Literal["stop", "cancel", "confirm", "reject", "dictate_on", "dictate_off", "new_chat", "help"]
CONTROLS: tuple[str, ...] = (
    "stop",
    "cancel",
    "confirm",
    "reject",
    "dictate_on",
    "dictate_off",
    "new_chat",
    "help",
)


class VoiceDecision(BaseModel):
    """What the browser does with one utterance.

    ``tier``: 1 = matched by the catalogue, 2 = a small LLM picked a catalogue command (V2), 3 = forwarded unmatched
    to the chat, 4 = decided by the voice agent (V4, docs/voice-agent.md): its checked tool calls became ``actions``
    (UI), ``chat_text`` (planning work for the chat turn, after the actions) or a ``say`` (an answer or a question). ``kind: "none"`` is empty or noise-only text, or a ``control`` / ``chat`` decision the confidence
    gate downgraded (``low_confidence``; ``say`` asks "Did you say ...?", and ``command_id``, ``control`` and
    ``chat_text`` stay filled so a client could offer a retry).
    """

    kind: DecisionKind
    command_id: str | None = None
    tier: Literal[1, 2, 3, 4] = 1
    text: str = ""
    normalised: str = ""
    actions: list[dict[str, Any]] = Field(default_factory=list)
    chat_text: str | None = None
    model: str | None = None
    control: ControlName | None = None
    say: str | None = None
    slots: dict[str, Any] = Field(default_factory=dict)
    low_confidence: bool = False
    # Already carried out: the stream sent this decision in an ``agent`` event before the transcript was there (view
    # changes only). The browser shows it, and does not do it again.
    applied: bool = False


class RouteRequest(BaseModel):
    """``POST /api/v1/voice/route``: a final transcript and the screen.

    ``no_speech_prob`` and ``avg_logprob`` are the recogniser's confidence (Gridwright Voice's ``final``); the browser's
    speech API has none, so without them no confidence gate applies.
    """

    text: str = Field(default="", max_length=2000)
    context: ScreenContext | None = None
    # The chat thread: the voice agent keeps its recent turns per thread ("the second one" after its question).
    thread_id: str | None = Field(default=None, max_length=64)
    no_speech_prob: float | None = None
    avg_logprob: float | None = None
