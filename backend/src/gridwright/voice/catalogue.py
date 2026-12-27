"""The voice command catalogue (``catalogue.yaml``): loaded, validated and compiled once.

Commands are data, matching is code, like the rule book (``gridwright.rules.rulebook``). The same file gives the help
list (``GET /api/v1/voice/commands``) and the ``prompt`` that tells Gridwright Voice's speech recognition what to expect.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from gridwright.voice.actions import PANELS, UI_ACTION_TYPES, VIEWS, ZOOM_STEPS
from gridwright.voice.models import CONTROLS
from gridwright.voice.normalise import Normaliser
from gridwright.voice.slots import RESOLVERS, SLOT_EXTRAS

CATALOGUE_FILE = Path(__file__).with_name("catalogue.yaml")
CommandKind = Literal["ui", "chat", "control", "dictate"]
_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
_WHOLE_PLACEHOLDER = re.compile(r"^\{[a-z_][a-z0-9_]*\}$")
PROMPT_MAX_CHARS = 900  # Whisper keeps the last 223 tokens of its prompt, about 900 characters
# The values a literal action field may take, per action type and field (a "{slot}" is checked by its resolver).
ACTION_VALUES: dict[tuple[str, str], frozenset[str]] = {
    ("set_view", "view"): frozenset(VIEWS),
    ("focus_feeder", "view"): frozenset(VIEWS),
    ("zoom", "zoom"): frozenset(ZOOM_STEPS),
    ("open_panel", "panel"): frozenset(PANELS),  # the store ignores "all" for open_panel
    ("close_panel", "panel"): frozenset((*PANELS, "all")),
}


class Command(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z_]+(\.[a-z_]+)+$")
    kind: CommandKind
    patterns: tuple[str, ...] = Field(min_length=1)
    examples: tuple[str, ...] = Field(min_length=1)
    slots: dict[str, str] = Field(default_factory=dict, description="slot name -> resolver name")
    actions: tuple[dict[str, Any], ...] = ()
    chat: str | None = None
    model: str | None = None
    control: str | None = None
    say: str | None = None

    _compiled: tuple[re.Pattern[str], ...] = PrivateAttr(default=())

    @model_validator(mode="after")
    def _consistent(self) -> Command:
        unknown = sorted(set(self.slots.values()) - set(RESOLVERS))
        if unknown:
            raise ValueError(f"{self.id}: unknown slot resolvers {unknown}")
        compiled = []
        for pattern in self.patterns:
            missing = sorted(set(_PLACEHOLDER.findall(pattern)) - set(self.slots))
            if missing:
                raise ValueError(f"{self.id}: pattern uses undeclared slots {missing}: {pattern!r}")
            try:
                compiled.append(re.compile(_PLACEHOLDER.sub(r"(?P<\1>.+?)", pattern)))
            except re.error as exc:
                raise ValueError(f"{self.id}: invalid pattern {pattern!r}: {exc}") from exc
        self._compiled = tuple(compiled)
        templates = [
            self.chat or "",
            self.say or "",
            self.model or "",
            *(str(v) for a in self.actions for v in a.values()),
        ]
        # Derived slots: "{feeder_name}" (the feeder's display name), "{study_name}", "{study_text}", "{study_model}".
        known = set(self.slots) | {f"{n}_{x}" for n, r in self.slots.items() for x in SLOT_EXTRAS.get(r, ())}
        stray = sorted({s for t in templates for s in _PLACEHOLDER.findall(t)} - known)
        if stray:
            raise ValueError(f"{self.id}: templates use undeclared slots {stray}")
        if self.kind == "ui":
            if not self.actions:
                raise ValueError(f"{self.id}: a ui command needs actions")
            bad = sorted({str(a.get("type")) for a in self.actions} - UI_ACTION_TYPES)
            if bad:
                raise ValueError(f"{self.id}: unknown UI action types {bad}")
            for action in self.actions:
                for key, value in action.items():
                    allowed = ACTION_VALUES.get((str(action.get("type")), key))
                    if allowed is None or (isinstance(value, str) and _WHOLE_PLACEHOLDER.match(value)):
                        continue
                    if value not in allowed:
                        raise ValueError(
                            f"{self.id}: {action.get('type')}.{key} must be one of {sorted(allowed)} "
                            f"or a slot, not {value!r}"
                        )
        if self.kind == "chat" and not self.chat:
            raise ValueError(f"{self.id}: a chat command needs the chat text")
        if self.kind == "control" and self.control not in CONTROLS:
            raise ValueError(f"{self.id}: control must be one of {CONTROLS}")
        return self

    @property
    def compiled(self) -> tuple[re.Pattern[str], ...]:
        return self._compiled

    def help(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "examples": list(self.examples), "say": self.say}


class Catalogue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    vocabulary: tuple[str, ...] = ()
    spoken: tuple[str, ...] = ()  # sentences as they are said, for the prompt
    corrections: dict[str, str] = Field(default_factory=dict)
    fillers: tuple[str, ...] = ()
    noise: tuple[str, ...] = ()
    commands: tuple[Command, ...] = Field(min_length=1)

    _normaliser: Normaliser | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _unique(self) -> Catalogue:
        ids = [c.id for c in self.commands]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate command ids: {duplicates}")
        return self

    @property
    def normalise(self) -> Normaliser:
        if self._normaliser is None:
            self._normaliser = Normaliser(self.corrections, self.fillers, self.noise)
        return self._normaliser

    def get(self, command_id: str) -> Command | None:
        return next((c for c in self.commands if c.id == command_id), None)

    def action_types(self) -> set[str]:
        return {str(a.get("type")) for c in self.commands for a in c.actions}

    def prompt(self, extra_terms: Iterable[str] = ()) -> str:
        """What speech recognition is told to expect (Whisper's ``initial_prompt``): the terms, with the names on screen
        (``extra_terms``), and the sentences in :attr:`spoken`, whose style it goes on in."""
        terms = dict.fromkeys([*(t for t in extra_terms if t), *self.vocabulary])
        said = " ".join(self.spoken)
        room = PROMPT_MAX_CHARS - len(said)
        text = "Grid planning terms: " + ", ".join(terms)
        return f"{text if len(text) < room else text[: room - 2].rsplit(',', 1)[0]}. {said}".strip()


def parse_catalogue(data: dict[str, Any]) -> Catalogue:
    return Catalogue.model_validate({**data, "version": str(data.get("version", ""))})


@cache
def builtin_catalogue() -> Catalogue:
    return parse_catalogue(yaml.safe_load(CATALOGUE_FILE.read_text(encoding="utf-8")))
