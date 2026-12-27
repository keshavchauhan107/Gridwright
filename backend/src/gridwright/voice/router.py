"""The voice router: one transcript and the screen context in, one :class:`VoiceDecision` out.

Tier 1 matches the catalogue (deterministic, about a millisecond). What it does not match is offered to Tier 2
(``gridwright.voice.intent``: a small LLM picks a catalogue command, run by ``VoiceRuntime``); what neither takes goes to
the chat turn unchanged as Tier 3, where the rule planner or the LLM agents answer it.
``route`` is synchronous and never touches the database: feeder names come from an in-memory index.

The confidence gate (docs/voice-control.md section 6, F1): when the recogniser's final is unreliable
(``no_speech_prob`` above ``no_speech_max`` or ``avg_logprob`` below ``logprob_min``), ``ui`` and ``dictate``
decisions stand, but ``control`` and ``chat`` decisions become ``kind: "none"`` with ``low_confidence`` and a
"Did you say ...?" ``say``, so a cough heard as "Yes." cannot approve a pending change. So do those that turn the camera on
or take its picture.
"""

from __future__ import annotations

import re
from typing import Any

from gridwright.voice.actions import uses_camera
from gridwright.voice.catalogue import Catalogue, Command, builtin_catalogue
from gridwright.voice.context import ScreenContext, parse_context
from gridwright.voice.models import VoiceDecision
from gridwright.voice.slots import RESOLVERS, FeederIndex, SlotEnv, display_value, slot_extras

_WHOLE = re.compile(r"^\{([a-z_][a-z0-9_]*)\}$")
_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
_MEANINGFUL = re.compile(r"[^\W\d_]{2,}|\d")
# faster-whisper's own defaults; GRIDWRIGHT_VOICE_NO_SPEECH_MAX and GRIDWRIGHT_VOICE_LOGPROB_MIN override them.
NO_SPEECH_MAX = 0.6
LOGPROB_MIN = -1.0
_GATED_KINDS = frozenset({"control", "chat"})
# A question is not an approval (C1): "Yes?", "Approve?", "Can you do it?" do not confirm or reject anything.
_NOT_FROM_A_QUESTION = frozenset({"confirm", "reject"})
_TRAILING_PUNCT = re.compile(r"[\s.?!]+$")


class VoiceRouter:
    def __init__(
        self,
        catalogue: Catalogue | None = None,
        feeders: FeederIndex | None = None,
        *,
        no_speech_max: float = NO_SPEECH_MAX,
        logprob_min: float = LOGPROB_MIN,
    ) -> None:
        self.catalogue = catalogue or builtin_catalogue()
        self.feeders = feeders if feeders is not None else FeederIndex()
        self.no_speech_max = no_speech_max
        self.logprob_min = logprob_min

    def route(
        self,
        text: str,
        context: ScreenContext | dict[str, Any] | None = None,
        no_speech_prob: float | None = None,
        avg_logprob: float | None = None,
    ) -> VoiceDecision:
        return self.gate(self._route(text, context), no_speech_prob, avg_logprob)

    def gate(
        self, decision: VoiceDecision, no_speech_prob: float | None = None, avg_logprob: float | None = None
    ) -> VoiceDecision:
        """The confidence gate, for a Tier 1 decision and for a Tier 2 one picked later (VoiceRuntime)."""
        return held_back(decision) if self.unreliable(no_speech_prob, avg_logprob) else decision

    def env(self, context: ScreenContext | dict[str, Any] | None) -> SlotEnv:
        """What the slot resolvers look at for this screen (shared with Tier 2)."""
        return SlotEnv(parse_context(context), self.feeders)

    def unreliable(self, no_speech_prob: float | None, avg_logprob: float | None) -> bool:
        """A final the recogniser was unsure of; ``None`` (no confidence given, e.g. browser speech) never is."""
        return (no_speech_prob is not None and no_speech_prob > self.no_speech_max) or (
            avg_logprob is not None and avg_logprob < self.logprob_min
        )

    def _route(self, text: str, context: ScreenContext | dict[str, Any] | None) -> VoiceDecision:
        heard = (text or "").strip()
        screen = parse_context(context)
        normalised = self.catalogue.normalise(heard)
        if not _MEANINGFUL.search(normalised):
            return VoiceDecision(kind="none", tier=1, text=heard, normalised=normalised)
        env = SlotEnv(screen, self.feeders)
        question = heard.endswith("?")
        for command in self.catalogue.commands:
            if question and command.kind == "control" and command.control in _NOT_FROM_A_QUESTION:
                continue
            for pattern in command.compiled:
                match = pattern.fullmatch(normalised)
                if match is None:
                    continue
                resolved = _resolve(command, match, env)
                if resolved is not None:
                    return _decide(command, *resolved, heard, normalised)
                # The words fit but a slot did not resolve ("open feeder xyz", "run a load flow" with no feeder
                # open): try the other commands, then let the agent ask. Nothing is guessed.
        return VoiceDecision(kind="chat", tier=3, text=heard, normalised=normalised, chat_text=heard)


def held_back(decision: VoiceDecision) -> VoiceDecision:
    """What becomes of a decision on an unsure transcript: control, chat and the camera are asked about first."""
    camera = uses_camera(decision.actions)
    if decision.kind in _GATED_KINDS or camera:
        decision.kind = "none"
        decision.actions = [] if camera else decision.actions
        decision.low_confidence = True
        decision.say = did_you_say(decision.text)
    return decision


def did_you_say(text: str) -> str:
    return f'Did you say "{_TRAILING_PUNCT.sub("", text.strip())}"?'


def _resolve(
    command: Command, match: re.Match[str], env: SlotEnv
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The slot values (for actions and chat text) and their display forms (for `say`), or ``None``."""
    groups = match.groupdict()
    values: dict[str, Any] = {}
    shown: dict[str, Any] = {}
    for name, resolver in command.slots.items():
        raw = groups.get(name)
        value = RESOLVERS[resolver](raw, env)
        if value is None:
            return None
        values[name] = value
        shown[name] = display_value(resolver, value, raw)
        for extra, extra_value in slot_extras(resolver, value, env).items():
            values[f"{name}_{extra}"] = shown[f"{name}_{extra}"] = extra_value
    return values, shown


def _decide(
    command: Command, slots: dict[str, Any], shown: dict[str, Any], heard: str, normalised: str
) -> VoiceDecision:
    decision = VoiceDecision(
        kind=command.kind,
        command_id=command.id,
        tier=1,
        text=heard,
        normalised=normalised,
        say=str(_fill(command.say, shown)) if command.say else None,
        slots=slots,
    )
    if command.kind == "ui":
        decision.actions = [_fill(dict(a), slots) for a in command.actions]
    elif command.kind == "chat":
        decision.chat_text = _fill(command.chat, slots)
        decision.model = _fill(command.model, slots) if command.model else None
    elif command.kind == "control":
        decision.control = command.control  # type: ignore[assignment]  # validated against CONTROLS on load
    elif command.kind == "dictate":
        decision.chat_text = _fill(command.chat, slots) if command.chat else heard
    return decision


def _fill(value: Any, slots: dict[str, Any]) -> Any:
    """Put slot values into a template; a value that is exactly ``"{slot}"`` keeps the slot's type (numbers)."""
    if isinstance(value, str):
        whole = _WHOLE.match(value)
        if whole:
            return slots[whole.group(1)]
        return _PLACEHOLDER.sub(lambda m: str(slots[m.group(1)]), value)
    if isinstance(value, dict):
        return {k: _fill(v, slots) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_fill(v, slots) for v in value]
    return value
