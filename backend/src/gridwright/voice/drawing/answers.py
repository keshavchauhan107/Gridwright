"""Short answers to the app's own questions, read without a model call.

* :func:`said_yes` and :func:`said_no`: the answer to a read-back ("Remove DT3?"). Only code decides that, never a model.
* :func:`answer`: "75", "the second one", "at the breaker". The app asked for exactly one thing
  (:class:`~gridwright.voice.drawing.state.Waiting`), so a number, a place in the row or a name completes the call.

Anything else goes to the model, which is told what was asked.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from gridwright.voice.context import ScreenContext
from gridwright.voice.drawing.amounts import after_size, quantity
from gridwright.voice.drawing.state import Waiting
from gridwright.voice.selectors import KIND_WORDS, Drawn, Element, Target, resolve

WORDS_MAX = 8
_LEAD = re.compile(
    r"^(?:(?:ok(?:ay)?|please|make it|(?:let'?s |we'?ll )?(?:use|take|go with)|with|let'?s say|say|put it|add it|connect it|call it|name it|set it|it'?s|"
    r"it is|to|at|on|from|after|near|the end of|a|an|the|then|um|uh)\s+)+",
    re.I,
)
# "The 250 one", "250 kVA one" (but "twenty one" is a number).
_ONE = re.compile(r"(\d(?: ?[a-z]+)?) one$", re.I)
_ENDS = re.compile(r"(?:[\s,.!]*\b(?:please|then|now|instead|thanks|thank you))+[\s.!]*$", re.I)
# The start of a new request, not of an answer.
_REQUEST = re.compile(
    r"^(?:please\s+)?(?:select|add|draw|put a|open|close|zoom|show|hide|delete|remove|change|undo|redo|go|run|check|validate|"
    r"switch|connect|what|which|how|why|is|are|can|where|who|when)\s",
    re.I,
)
_NTH = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1, "former": 1, "latter": -1, "other": 2,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5,
}  # fmt: skip
_ROW = re.compile(rf"(?:number )?({'|'.join(_NTH)})(?: one)?")
_HERE = frozenset(
    {"here", "there", "right here", "this", "this one", "that", "that one", "it", "selected", "selected one"}
)
_EVERY = re.compile(r"\b(?:each|both|every|all of them)\b", re.I)
_YES = (
    "yes", "yeah", "yep", "yup", "yah", "sure", "ok", "okay", "right", "all right", "alright", "correct", "exactly",
    "absolutely", "definitely", "certainly", "of course", "confirm", "confirmed", "approve", "approved", "accept",
    "proceed", "agreed", "go ahead", "go for it", "do it", "do that", "please do", "that's right", "that is right",
    "that's correct", "that is correct",
)  # fmt: skip
_NO = (
    "no", "nope", "nah", "don't", "do not", "never mind", "nevermind", "cancel", "reject", "decline", "leave it",
    "leave that", "leave them", "keep it", "keep them", "forget it", "forget that", "skip it", "skip that", "stop",
    "abort", "not now", "not that", "drop it",
)  # fmt: skip
# Words that may stand around a yes or a no without changing it.
_AROUND = frozenset(
    {"please", "then", "now", "just", "it", "that", "this", "them", "these", "those", "thanks", "thank", "you", "so",
     "well", "oh", "um", "uh", "do", "anyway", "all", "both", "the", "a", "an", "is"}
)  # fmt: skip
_ANSWER_WORDS_MAX = 7
_SIZES = ("rating", "energy", "length")
_MEASURED = ("rating", "length", "load", "demand")  # properties whose value is a size
_PLACES = ("at", "target", "from", "to")


def said_yes(said: str, question: str) -> bool:
    """Whether the words are a plain yes to ``question``: "yes", "okay do it", "yes, remove the transformer". Nothing that
    may limit it counts as one: "yes, but not the load", "yes, DT3" to "Remove DT3 and DT4?", or "yes?"."""
    return _plain(said, _YES, question)


def said_no(said: str, question: str) -> bool:
    """Whether the words are a plain no: "no", "no, leave it", "cancel that"."""
    return _plain(said, _NO, question)


def turned_down(said: str) -> bool:
    """Whether the words begin with a no, whatever comes after it ("no, the other one")."""
    words = _words(said)
    while words and words[0] in _AROUND:
        words = words[1:]
    return any(words[: len(p.split())] == p.split() for p in _NO)


def _plain(said: str, phrases: Sequence[str], question: str) -> bool:
    if said.rstrip().endswith("?"):
        return False
    words = _words(said)
    if len(words) > _ANSWER_WORDS_MAX:
        return False
    may_follow = _AROUND | _repeatable(question)
    found = False
    while words:
        phrase = next((p for p in phrases if words[: len(p.split())] == p.split()), None)
        if phrase is not None:
            found, words = True, words[len(phrase.split()) :]
        elif words[0] in (may_follow if found else _AROUND):
            words = words[1:]
        else:
            return False
    return found


def _repeatable(question: str) -> set[str]:
    """The words of a question that say nothing new in its answer: its verb, and what it is about if that is one thing."""
    words = _words(question.split("(")[0])
    several = "and" in words or "with" in words
    return {w for w in (words[:1] if several else words) if w.isalpha()}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9][a-z0-9']*", text.lower().replace("\N{RIGHT SINGLE QUOTATION MARK}", "'"))


def answer(
    waiting: Waiting, said: str, found: Sequence[Element], screen: ScreenContext, drawn: Drawn
) -> dict[str, Any] | None:
    """The waiting call's arguments with the answer filled in; None when the words are no plain answer to the question."""
    text = re.sub(r"[\s.!?,]+$", "", said.strip())
    words = text.split()
    if not words or len(words) > WORDS_MAX or (_REQUEST.match(text + " ") and len(words) > 1):
        return None
    plain = _ONE.sub(r"\1", _LEAD.sub("", text + " ").strip() or text)
    low = plain.lower()
    args, missing = dict(waiting.call.arguments), waiting.missing
    if missing in _SIZES:
        return {**args, missing: low} if _size_alone(low) else None
    if missing == "value" and args.get("property") in _MEASURED and not _size_alone(low):
        return None
    if missing in ("value", "type"):
        return {**args, missing: plain} if len(words) <= 6 else None
    if missing == "state":
        return {**args, missing: low} if low in ("open", "closed", "close", "opened") else None
    if missing == "each":
        if _EVERY.search(text):
            return {**args, "each": True}
        if waiting.options and re.search(r"\blast\b", low):
            return {**args, "at": {"ref": waiting.options[-1]}}
        return None
    if missing not in _PLACES:
        return None
    ref = _one_of(low, waiting.options, found, screen, drawn)
    return {**args, missing: {"ref": ref}} if ref else None


def _size_alone(said: str) -> bool:
    """Whether the words are a size and no more: "60 kVA", "75 kVA each", not "60 kVA, and put it at the breaker"."""
    more = set(re.findall(r"[a-z]+", _ENDS.sub("", after_size(said))))
    return quantity(said) is not None and more <= (KIND_WORDS.keys() | {"each", "one", "long"})


def _one_of(
    said: str, options: Sequence[str], found: Sequence[Element], screen: ScreenContext, drawn: Drawn
) -> str | None:
    """The one element the words name: among those the question offered, else on the feeder."""
    if said in _HERE:
        refs = resolve(Target(which="selected"), found, screen, drawn).refs
        return refs[0] if len(refs) == 1 else None
    if options and (nth := _ROW.fullmatch(said)):
        n = _NTH[nth.group(1)]
        index = n - 1 if n > 0 else len(options) + n
        return options[index] if 0 <= index < len(options) else None
    among = [e for e in found if e.ref in options] if options else list(found)
    targets = [Target(id=said), Target(label=said)]
    if said in KIND_WORDS:
        targets.append(Target(kind=said))
    for target in targets:
        refs = resolve(target, among, screen, drawn).refs
        if len(refs) == 1:
            return refs[0]
    return None
