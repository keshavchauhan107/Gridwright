"""Tier 2 of the voice router: a small LLM picks a catalogue command for what the catalogue's patterns did not match.

Tier 1 (the patterns) is exact: "close the chat" matches, "close the chatbot panel" or "get rid of the toolbar" do
not. Those used to go to the chat agent, which plans networks and cannot close a panel. Here the fast model reads the
sentence and the screen and answers with strict JSON: one catalogue command id (or "chat" / "none") and the raw slot
values. It never makes an action itself:

* it can only name a command of the catalogue (an enum in the JSON schema), and the action comes from that command;
* every slot value goes through the same deterministic resolvers as Tier 1 (a feeder must exist, a panel must be one
  of the panels), so an invented feeder or panel sends the sentence to the chat instead;
* approvals are never decided here: ``confirm`` and ``reject`` are not offered (they stay Tier 1 only);
* the confidence gate still applies afterwards (``VoiceRouter.gate``);
* when the model is slow, unreachable or answers nonsense, the decision stays Tier 3 (the chat), as before.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from gridwright.core.logging import get_logger
from gridwright.llm.gateway import LLMClient
from gridwright.voice.catalogue import Catalogue, Command
from gridwright.voice.context import ScreenContext, parse_context
from gridwright.voice.models import VoiceDecision
from gridwright.voice.slots import (
    OVERLAY_WORDS,
    PANEL_WORDS,
    RESOLVERS,
    STUDY_TYPES,
    SlotEnv,
    display_value,
    slot_extras,
)

log = get_logger(__name__)

# Never chosen by a model: an approval must be said in words the catalogue knows (docs/voice-control.md rule 6).
NOT_FOR_TIER2 = frozenset({"control.confirm", "control.reject"})
CHAT, NONE = "chat", "none"

# Slots whose values are a closed list: the model is shown the canonical values and may answer with one directly.
ENUMS: dict[str, tuple[str, ...]] = {
    "panel": tuple(dict.fromkeys(PANEL_WORDS.values())),
    "overlay": tuple(dict.fromkeys(OVERLAY_WORDS.values())),
    "overlay_named": tuple(dict.fromkeys(OVERLAY_WORDS.values())),
    "view": ("geo", "schematic"),
    "study_type": tuple(STUDY_TYPES),
}
SLOT_HELP = {
    "feeder": "a feeder name or code as the user said it",
    "feeder_or_active": "a feeder name or code as said; leave out for the feeder on screen",
    "number": "a number",
    "zoom_level": "a map zoom level 0-22",
    "zoom_percent": "a schematic zoom percentage 10-800",
    "text": "free text",
    "study": "leave out (the study on screen)",
    "camera": "leave out",
    "camera_on": "leave out",
}

SYSTEM = """You map one spoken command of a grid-planning web app to one command of its catalogue.
The user spoke it; speech recognition may have misheard words. The screen line says what is open now.

Commands (id: what it does; slots):
{commands}

Answer with JSON only: {{"command": "<id>", "slots": {{"<slot>": "<value>"}}, "reason": "<at most 10 words>"}}
- Pick the command that does what the user wants, even if they worded it differently ("get rid of the chatbot" is
  closing the chat panel; "bring up the tools" is opening the map toolbar).
- Slots: use one of the listed values when a slot has a list; otherwise the user's own words.
- "chat": the user asks a question or wants something no command does (drawing, editing, designing, explaining,
  questions about the network). It goes to the planning assistant.
- "none": not a command at all (noise, talking to someone else).
Never invent a feeder: give the name as heard."""


class IntentModel:
    """Asks the fast model for a catalogue command and checks its answer with the Tier 1 resolvers."""

    def __init__(
        self, llm: LLMClient, catalogue: Catalogue, *, timeout_s: float = 6.0, max_words: int = 25
    ) -> None:
        self.llm = llm
        self.catalogue = catalogue
        self.timeout_s = timeout_s
        self.max_words = max_words
        self.commands = [c for c in catalogue.commands if c.id not in NOT_FOR_TIER2]
        self.system = SYSTEM.format(commands="\n".join(_describe(c) for c in self.commands))

    async def pick(
        self, text: str, context: ScreenContext | dict[str, Any] | None, env: SlotEnv
    ) -> VoiceDecision | None:
        """A Tier 2 decision, or ``None`` to leave the sentence to the chat (Tier 3)."""
        heard = (text or "").strip()
        if not heard or len(heard.split()) > self.max_words:  # long requests are work for the agents
            return None
        screen = parse_context(context)
        user = f"Screen: {screen.summary() if screen else 'nothing open'}\nSaid: {heard}"
        try:
            response = await asyncio.wait_for(
                self.llm.chat(
                    [{"role": "system", "content": self.system}, {"role": "user", "content": user}],
                    role="fast",
                    temperature=0,
                    json_schema=self._schema(),
                    max_tokens=200,
                ),
                self.timeout_s,
            )
            answer = _json(response.content)
        except Exception as exc:  # slow, unreachable or unreadable: the chat answers, as without Tier 2
            log.info("voice tier 2 unavailable", error=str(exc)[:200])
            return None
        command_id = str(answer.get("command", CHAT))
        reason = str(answer.get("reason", ""))[:120]
        if command_id == NONE:
            return VoiceDecision(kind="none", tier=2, text=heard, normalised=self.catalogue.normalise(heard))
        command = self.catalogue.get(command_id)
        if command_id == CHAT or command is None or command.id in NOT_FOR_TIER2:
            return None
        given = answer.get("slots")
        raw: dict[str, Any] = given if isinstance(given, dict) else {}
        resolved = resolve_slots(command, raw, env)
        if (
            resolved is None
        ):  # a slot the resolvers reject (unknown feeder, no such panel): nothing is guessed
            log.info("voice tier 2 slot rejected", command=command.id, slots=raw, reason=reason)
            return None
        from gridwright.voice.router import _decide  # the same decision builder as Tier 1

        decision = _decide(command, *resolved, heard, self.catalogue.normalise(heard))
        decision.tier = 2
        log.info("voice tier 2", command=command.id, reason=reason)
        return decision

    def _schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "command": {"type": "string", "enum": [c.id for c in self.commands] + [CHAT, NONE]},
                "slots": {"type": "object", "additionalProperties": {"type": ["string", "number"]}},
                "reason": {"type": "string"},
            },
            "required": ["command", "slots", "reason"],
            "additionalProperties": False,
        }


def resolve_slots(
    command: Command, raw: dict[str, Any], env: SlotEnv
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Slot values through the Tier 1 resolvers; a slot the model left out is resolved as unspoken (``None``)."""
    values: dict[str, Any] = {}
    shown: dict[str, Any] = {}
    for name, resolver in command.slots.items():
        given = raw.get(name)
        text = None if given in (None, "") else str(given).strip()
        if text is not None and text in ENUMS.get(resolver, ()):
            value: Any = text  # a canonical value from the list the model was shown
        else:
            value = RESOLVERS[resolver](text.lower() if text else None, env)
        if value is None:
            return None
        values[name] = value
        shown[name] = display_value(resolver, value, text)
        for extra, extra_value in slot_extras(resolver, value, env).items():
            values[f"{name}_{extra}"] = shown[f"{name}_{extra}"] = extra_value
    return values, shown


def _describe(command: Command) -> str:
    what = "; ".join(command.examples[:2])
    slots = ", ".join(
        f"{name}: {' | '.join(ENUMS[r]) if r in ENUMS else SLOT_HELP.get(r, r)}"
        for name, r in command.slots.items()
    )
    return f"- {command.id} ({command.kind}): e.g. {what}" + (f"; slots: {slots}" if slots else "")


def _json(text: str) -> dict[str, Any]:
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        raise ValueError(f"no JSON in the answer: {text[:80]!r}")
    data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("the answer is not an object")
    return data
