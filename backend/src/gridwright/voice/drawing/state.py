"""What lasts between the utterances of someone drawing by voice (docs/voice-agent.md section 8).

One :class:`DrawState` per browser tab, for the feeder on screen: what was drawn last, which elements were drawn by voice,
the steps to undo, an edit waiting for "yes" and a question waiting for its answer.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from gridwright.llm.gateway import ToolCall
from gridwright.voice.context import ScreenContext
from gridwright.voice.models import Asks, VoiceDecision
from gridwright.voice.selectors import Drawn, selected_refs, short

if TYPE_CHECKING:
    from gridwright.voice.agent import Looking
    from gridwright.voice.drawing.draft import Draft

ASK_TTL_S = 90.0  # a question or a read-back is forgotten after this long
STALE_S = 5.0  # the browser may report the selection from before an edit for this long
ANSWERED_S = 30.0  # an answer selects nothing: "it" is what it named for this long, whatever else is selected
STEPS_MAX = 20
QUESTION_MAX = 160  # characters of an open question the model is told

_clock: Callable[[], float] = time.monotonic


def _until() -> float:
    return _clock() + ASK_TTL_S


@dataclass(frozen=True)
class Step:
    """An applied edit: its history record, and what was drawn before it (for "undo")."""

    what: str  # in words ("added 2 lines from BUS 1")
    record_id: int | None  # None: only a busbar was turned, which is no change to the network
    last: tuple[str, ...]
    drawn: frozenset[str]
    bars: dict[str, str | None] = field(default_factory=dict)  # how the busbars it turned were drawn before


@dataclass
class Waiting:
    """A call that lacks one thing the app asked for. The next utterance may be the answer; the call is then completed
    and carried out, with the calls that came after it in the same reply."""

    call: ToolCall
    missing: str  # the argument the answer fills
    question: str
    options: tuple[str, ...] = ()  # refs of the elements the question offers
    rest: tuple[ToolCall, ...] = ()
    heard: str = ""  # the utterance the calls came from
    on_sight: bool = False  # the calls came from a picture of the camera: they are read back once complete
    until: float = field(default_factory=_until)


@dataclass
class Pending:
    """What is done on "yes": an edit read back to the user (a ``draft``, or the undoing of the history record ``undo``), or
    turning the camera on (a ``decision`` alone) and then what it is for: an action of the decision, or a picture."""

    question: str
    draft: Draft | None = None
    decision: VoiceDecision | None = None  # what the browser gets, once the draft is applied if there is one
    then: Pending | Waiting | None = None  # a question of the same reply that comes after the "yes"
    undo: int | None = None
    looking: Looking | None = None  # the picture of the camera the model asked for
    until: float = field(default_factory=_until)


@dataclass(frozen=True)
class Undone:
    """What became of an "undo": done (``changed``), read back first (``pending``: somebody else's change), or not
    possible."""

    say: str
    changed: bool = False
    pending: Pending | None = None
    drawn: Drawn = field(default_factory=Drawn)  # what counts as drawn from here on

    @property
    def shown(self) -> tuple[str, ...]:
        """What the browser frames after it: what came back or was changed back, else what was drawn before."""
        return self.drawn.pointed or self.drawn.last


@dataclass
class Doubt:
    """An unsure transcript the user was asked about ("Did you say ...?")."""

    text: str
    question: str
    until: float = field(default_factory=_until)


@dataclass
class DrawState:
    feeder: str | None = None
    last: tuple[str, ...] = ()  # refs of what the last step drew, in order
    #: refs of everything drawn by voice here: changing these is not read back
    drawn: frozenset[str] = frozenset()
    steps: list[Step] = field(default_factory=list)
    pending: Pending | None = None
    waiting: Waiting | None = None
    doubt: Doubt | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # one utterance at a time
    _pointed: tuple[str, ...] = ()  # refs last selected, zoomed to or opened by voice
    _stale: tuple[str, ...] = ()
    _stale_until: float = 0.0

    def on(self, feeder: str | None) -> DrawState:
        """The state for ``feeder``: with another feeder on screen drawing starts afresh. Old questions are dropped."""
        if feeder != self.feeder:
            self.feeder, self.last, self.drawn, self.steps = feeder, (), frozenset(), []
            self.pending = self.waiting = None
            self._pointed = self._stale = ()
        now = _clock()
        if self.pending is not None and now > self.pending.until:
            self.pending = None
        if self.waiting is not None and now > self.waiting.until:
            self.waiting = None
        if self.doubt is not None and now > self.doubt.until:
            self.doubt = None
        return self

    def refs(self) -> Drawn:
        """What "it", "the second one" and "each line" may mean."""
        stale = self._stale if _clock() < self._stale_until else ()
        return Drawn(self.last, self.drawn, stale, self._pointed)

    def points_at(self, refs: tuple[str, ...], screen: ScreenContext, stale_s: float = STALE_S) -> None:
        """What the last words were about, for a later "it"; the browser, showing ``screen``, selects it now."""
        self._pointed = refs
        self._outdated(screen, stale_s)

    @property
    def asking(self) -> tuple[Asks, str] | None:
        """What the app wants to know, and its question: what is said next may be the answer."""
        if self.doubt is not None:
            return "confirm", self.doubt.question
        if self.pending is not None:
            return "confirm", self.pending.question
        return ("answer", self.waiting.question) if self.waiting is not None else None

    def asks(self, asked: Pending | Waiting | None) -> None:
        """What the app asks from here on (None: nothing). It replaces the question before it."""
        self.pending = asked if isinstance(asked, Pending) else None
        self.waiting = asked if isinstance(asked, Waiting) else None

    def commit(
        self,
        draft: Draft,
        record_id: int | None,
        screen: ScreenContext,
        bars: dict[str, str | None] | None = None,
    ) -> None:
        """``draft`` was applied, while the browser showed ``screen``; ``bars``: how the busbars it turned were drawn."""
        step = Step(draft.did, record_id, self.last, self.drawn, bars or {})
        self.steps = [*self.steps, step][-STEPS_MAX:]
        self.last, self.drawn, self._pointed = draft.last, frozenset(draft.drawn), ()
        # what was drawn gets selected now: until the browser says so, its selection is the one from before
        self._outdated(screen if draft.added else None)

    def undone(self, screen: ScreenContext) -> None:
        """The last step was taken back."""
        step = self.steps.pop()
        self.last, self.drawn, self._pointed = step.last, step.drawn, ()
        self._outdated(screen)

    def _outdated(self, screen: ScreenContext | None, stale_s: float = STALE_S) -> None:
        self._stale = tuple(selected_refs(screen)) if screen is not None else ()
        self._stale_until = _clock() + stale_s

    def prompt(self) -> dict[str, Any]:
        """What the model is told of it: what was drawn last, and the app's open question."""
        out: dict[str, Any] = {}
        if self.last:
            out["last_drawn"] = [short(ref.split(":", 1)[-1]) for ref in self.last[-6:]]
        asked = self.waiting or self.pending
        if asked is not None:
            out["app_asked"] = asked.question[:QUESTION_MAX]
        if self.waiting is not None:  # the call the answer belongs to
            out["about"] = {"tool": self.waiting.call.name, **self.waiting.call.arguments}
        return out
