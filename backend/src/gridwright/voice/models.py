"""The voice decision contract (docs/voice-control.md section 6)."""

from __future__ import annotations

from typing import Any, Literal, get_args

from pydantic import BaseModel, Field

from gridwright.voice.context import ScreenContext

DecisionKind = Literal["ui", "chat", "control", "dictate", "none"]
Asks = Literal["confirm", "answer"]
# What the voice agent looks at: the map or the diagram, what the camera shows, or its last seconds.
LookAt = Literal["screen", "camera", "clip"]
VoiceMode = Literal["command", "dictate"]
ControlName = Literal[
    "stop",
    "cancel",
    "confirm",
    "reject",
    "dictate_on",
    "dictate_off",
    "new_chat",
    "help",
    "speak_on",
    "speak_off",
    "repeat",
]
IMAGE_MAX_CHARS = 4_000_000  # about 3 MB; the browser sends some 200 kB
SPOKEN_MAX_CHARS = 1000  # of one reply read aloud: about a minute
ANSWER_MAX_CHARS = 100_000  # of a chat answer whose gist is wanted
CONTROLS: tuple[str, ...] = get_args(ControlName)


class VoiceDecision(BaseModel):
    """What the browser does with one utterance.

    ``tier``: 1 = matched by the catalogue, 2 = a small LLM picked a catalogue command (V2), 3 = forwarded unmatched
    to the chat, 4 = decided by the voice agent (V4, docs/voice-agent.md): its checked tool calls became ``actions``
    (UI), ``chat_text`` (planning work for the chat turn, after the actions) or a ``say`` (an answer or a question).
    An edit of the network is done already when the decision arrives; its ``network_changed`` action makes the browser
    load the feeder again.

    ``kind: "none"`` is empty or noise-only text, or a ``control`` / ``chat`` decision the confidence gate downgraded
    (``low_confidence``; ``say`` asks "Did you say ...?", and ``command_id``, ``control`` and ``chat_text`` stay filled
    so a client could offer a retry).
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
    # What to read aloud, written for the ear (``aloud.py``); None for what is only seen, such as a view that changes.
    speak: str | None = None
    # The app's open question, and what it wants: "confirm" is answered by a yes or no (said, or a button that sends the
    # word), "answer" by anything else. It stays open over a look around, so it may be an earlier decision's question.
    ask: Asks | None = None
    question: str | None = None
    # The edit could not be stored; ``say`` tells why, and the actions show the feeder as it is.
    failed: bool = False
    slots: dict[str, Any] = Field(default_factory=dict)
    low_confidence: bool = False
    # Already carried out: the stream sent this decision in an ``agent`` event before the transcript was there (view
    # changes only). The browser shows it, and does not do it again.
    applied: bool = False
    # ``say`` answers a question, so it stays on screen longer than a confirmation.
    is_answer: bool = False
    # The model wants to see something: carry out the actions, then send a picture of ``look_at`` with this id
    # (``LookRequest``). The answer to that is the rest of the decision.
    look: str | None = None
    look_at: LookAt = "screen"


class RouteRequest(BaseModel):
    """``POST /api/v1/voice/route``: a final transcript and the screen.

    ``no_speech_prob`` and ``avg_logprob`` are the recogniser's confidence (Gridwright Voice's ``final``); the browser's
    speech API has none, so without them no confidence gate applies.
    """

    text: str = Field(default="", max_length=2000)
    context: ScreenContext | None = None
    # The chat thread, for the edit history.
    thread_id: str | None = Field(default=None, max_length=64)
    # The browser tab: the voice agent keeps its recent turns and what was drawn per tab ("then two lines"). Without
    # one the chat thread stands in for it.
    session_id: str | None = Field(default=None, max_length=64)
    # "dictate": the browser types what is said, so nothing goes to the voice agent.
    mode: VoiceMode = "command"
    no_speech_prob: float | None = None
    avg_logprob: float | None = None
    # What the app was reading aloud while these words were heard: they may be its own.
    speaking: str | None = Field(default=None, max_length=SPOKEN_MAX_CHARS)


class SpeakRequest(BaseModel):
    """``POST /api/v1/voice/speak``: a text to read aloud."""

    text: str = Field(min_length=1, max_length=SPOKEN_MAX_CHARS)


class GistRequest(BaseModel):
    """``POST /api/v1/voice/gist``: a chat answer (markdown), of which the user hears the gist."""

    text: str = Field(default="", max_length=ANSWER_MAX_CHARS)


class LookRequest(BaseModel):
    """``POST /api/v1/voice/look``: the picture a decision asked for (``VoiceDecision.look``), and the screen as it is."""

    look: str = Field(max_length=64)
    # A data URL; a clip is one picture as well, with its frames side by side. Without one the browser could not take a
    # picture, and the model answers from what it knows.
    image: str | None = Field(
        default=None,
        max_length=IMAGE_MAX_CHARS,
        pattern=r"^data:image/(?:jpeg|png|webp);base64,[A-Za-z0-9+/]+=*$",
    )
    context: ScreenContext | None = None
    thread_id: str | None = Field(default=None, max_length=64)
    session_id: str | None = Field(default=None, max_length=64)
