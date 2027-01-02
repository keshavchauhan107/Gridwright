"""The app's own voice in the microphone (docs/voice-agent.md section 9).

The browser takes the app's voice out of what it records (echo cancellation), and most of the time nothing of it is left.
What is left must not be answered: an app that takes its own question for a command talks to itself, or draws. So the browser
says when it reads something aloud, and :class:`OwnVoice` compares what was heard meanwhile with what was being said at that
moment. The user may speak at the same time: words the app is not saying just then are always theirs, and so is everything
that goes on after the voice has stopped.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from difflib import SequenceMatcher

from gridwright.voice.aloud import aloud
from gridwright.voice.slots import letters

ONSET_MS = 300  # audio Gridwright Voice keeps from before the first word
TAIL_MS = 200  # and of the silence after the last one
AFTER_MS = (
    500  # the voice is still in the room, and on its way through the microphone, this long after it stopped
)
# How fast the voice speaks, in characters a second, at the least and at the most: which words it may have been saying. It is
# 9 to 14, but on a busy computer some of the microphone's audio is lost, and then its clock is behind.
SLOW, FAST = 7.0, 25.0
SHORT = 10  # letters; fewer must be the very words, more only most of them
ALIKE = 0.7
PREFIX = 8  # letters of the app's words in front of the user's that are cut off
KEPT = 6  # replies


@dataclass
class Said:
    """One reply read aloud, on the clock of the microphone's audio."""

    text: str
    from_ms: float
    to_ms: float | None = None  # still speaking

    def around(self, start_ms: float, end_ms: float) -> str:
        """The part of the text the voice was at in that time, as far as that is known: rather more than less."""
        first = int(max(0.0, start_ms - AFTER_MS - ONSET_MS - self.from_ms) / 1000 * SLOW)
        last = int(max(0.0, end_ms + ONSET_MS - self.from_ms) / 1000 * FAST) + SHORT
        return self.text[self.text.rfind(" ", 0, first) + 1 :][: max(0, last - first)]


class OwnVoice:
    """What the browser of one stream reads aloud, and what of the words heard is only that."""

    def __init__(self) -> None:
        self._said: deque[Said] = deque(maxlen=KEPT)

    def starts(self, text: str, now_ms: float, played_ms: float = 0.0) -> None:
        """``played_ms``: how much of the text was read before, when the voice goes on after an interruption."""
        self.stops(now_ms)
        self._said.append(Said(text, now_ms - max(0.0, played_ms)))

    def stops(self, now_ms: float) -> None:
        if self._said and self._said[-1].to_ms is None:
            self._said[-1].to_ms = now_ms

    @property
    def speaking(self) -> bool:
        return bool(self._said) and self._said[-1].to_ms is None

    def over(self, start_ms: float | None, end_ms: float | None) -> bool:
        """Whether the voice could be heard at any time of an utterance."""
        return self._during(start_ms, end_ms) is not None

    def hears_itself(self, words: object) -> bool:
        """Whether words that are still being recognised are only the voice's."""
        return isinstance(words, str) and self.speaking and not without_echo(words, self._said[-1].text)

    def without(self, heard: str, start_ms: float | None, end_ms: float | None) -> str:
        """What the user said of the words heard in an utterance: all of them, those after the app's, or nothing."""
        said = self._during(start_ms, end_ms)
        if said is None or start_ms is None or end_ms is None:
            return heard
        now = said.around(start_ms + ONSET_MS, end_ms - TAIL_MS)
        goes_on = said.to_ms is not None and end_ms - TAIL_MS > said.to_ms + AFTER_MS
        return without_echo(heard, now, all_of_it=not goes_on)

    def _during(self, start_ms: float | None, end_ms: float | None) -> Said | None:
        """The reply an utterance may hold the echo of. Whoever spoke before the voice began was not its echo."""
        if start_ms is None or end_ms is None:
            return None
        onset = start_ms + ONSET_MS
        for said in reversed(self._said):
            if onset >= said.from_ms and (said.to_ms is None or onset <= said.to_ms + AFTER_MS):
                return said
        return None


def without_echo(heard: str, spoken: str, *, all_of_it: bool = True) -> str:
    """``heard`` without the words of ``spoken`` in it. ``all_of_it``: the whole of it may be an echo, else only how it
    begins."""
    words = heard.split()
    told = _Letters.of(spoken)
    if not words or not told.text:
        return heard
    if all_of_it and told.sounds_like(_letters(heard)):
        return ""
    for n in range(len(words) - 1, 0, -1):
        begins = _letters(" ".join(words[:n]))
        if len(begins) >= PREFIX and told.has(begins):
            return " ".join(words[n:]).lstrip(" ,;:.!?-")
    return heard


def _letters(text: str) -> str:
    """The letters and digits of a text as it is read aloud: "TR-7", "T R 7" and "tr seven" are the same."""
    return re.sub(r"meter(?=s|$)", "metre", letters(aloud(text)))


@dataclass(frozen=True)
class _Letters:
    text: str
    ends: frozenset[int]  # where a word begins or ends

    @classmethod
    def of(cls, spoken: str) -> _Letters:
        text, ends = "", {0}
        for word in aloud(spoken).split():
            text += _letters(word)
            ends.add(len(text))
        return cls(text, frozenset(ends))

    def has(self, heard: str) -> bool:
        """Whether these are words of the text, and not parts of words: "no" is not in "now"."""
        at = self.text.find(heard)
        while at >= 0:
            if at in self.ends and at + len(heard) in self.ends:
                return True
            at = self.text.find(heard, at + 1)
        return False

    def sounds_like(self, heard: str) -> bool:
        if not heard or self.has(heard):
            return True
        if len(heard) < SHORT:
            return False
        blocks = SequenceMatcher(None, self.text, heard, autojunk=False).get_matching_blocks()
        return sum(b.size for b in blocks if b.size > 2) >= ALIKE * len(heard)
