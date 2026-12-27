"""Transcript normalisation before catalogue matching (docs/voice-control.md section 5).

Lower case; ``%`` read as `` percent``; ``-``, ``_`` and ``/`` read as spaces; punctuation dropped (a ``.`` is kept
only between digits); the catalogue's corrections applied ("bus bar" → "busbar"); hesitation sounds removed
anywhere and fillers removed at both ends ("can you please switch to schematic now").
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

_SPACE = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s.']|_")
_DOT = re.compile(r"(?<!\d)\.|\.(?!\d)")
_QUOTE = re.compile(r"(?<![a-z])'|'(?![a-z])")
# What speech recognition makes of "kVA": "100 kV-a-transformer", "75 kV-a", "100 kV ADT", "20 kV a loads", "the 250 kVa1".
# "At 11 kV a transformer" is a voltage. Of "to" before a size: "the rating of TR 7-1000 kVA". And of "undo": "On do that",
# and said alone "and do." or "on you." (only alone: "and do a validation" is a request).
_MISHEARD = tuple(
    (re.compile(heard, re.I), written)
    for heard, written in (
        (r"(?<![a-z])([km])\.?v[.-]a(r?)-(?=[a-z])", r"\1VA\2 "),
        (r"(?<![a-z])([km])\.?v[.-]a(r?)\b", r"\1VA\2"),
        (r"(\d\s?)kv a(?=dts?\b)", r"\1kVA "),
        (r"(\d\s?)kv a(?=\s+(?:each|ones?|loads|transformers|dts)\b|\s*(?:$|[.,;!?]))", r"\1kVA"),
        (r"(\d\s?)kva1\b", r"\1kVA one"),
        (
            r"\b((?!(?:of|to|by|at|with|from|or|and)\b)[a-z]+[\s-]?\d+)-(?=\d[\d,.]*\s?(?:[km]va|kw|kvar|kwh)\b)",
            r"\1 to ",
        ),
        (r"^\s*on do\b", "Undo"),
        (r"^\s*(?:and do|on you)(?=\W*$)", "Undo"),
    )
)


def units_written(text: str) -> str:
    """The text with sizes written as they were said, whatever speech recognition made of them."""
    for heard, written in _MISHEARD:
        text = heard.sub(written, text)
    return text


class Normaliser:
    def __init__(self, corrections: Mapping[str, str], fillers: Iterable[str], noise: Iterable[str]) -> None:
        pairs = sorted(((_basic(k), _basic(v)) for k, v in corrections.items()), key=lambda kv: -len(kv[0]))
        self._corrections = [(re.compile(rf"(?<!\w){re.escape(k)}(?!\w)"), v) for k, v in pairs if k]
        fill = sorted({_basic(f) for f in fillers if _basic(f)}, key=len, reverse=True)
        alternatives = "|".join(re.escape(f) for f in fill)
        self._lead = re.compile(rf"^(?:{alternatives})(?:\s+|$)") if fill else None
        self._trail = re.compile(rf"(?:^|\s+)(?:{alternatives})$") if fill else None
        words = sorted({_basic(n) for n in noise if _basic(n)}, key=len, reverse=True)
        self._noise = (
            re.compile(rf"(?<!\w)(?:{'|'.join(re.escape(n) for n in words)})(?!\w)") if words else None
        )

    def __call__(self, text: str) -> str:
        out = _basic(text)
        for pattern, replacement in self._corrections:
            out = pattern.sub(replacement, out)
        if self._noise is not None:
            out = _SPACE.sub(" ", self._noise.sub(" ", out)).strip()
        changed = True
        while changed and out:
            changed = False
            for edge in (self._lead, self._trail):
                if edge is not None and (m := edge.search(out)):
                    out = (out[: m.start()] + out[m.end() :]).strip()
                    changed = True
        return out


def _basic(text: str) -> str:
    """Lower case, ``%`` → `` percent``, separators and punctuation → spaces, single spaces."""
    out = text.lower().replace("%", " percent ").replace("\u2019", "'")
    out = out.replace("-", " ").replace("/", " ")
    out = _PUNCT.sub(" ", out)
    out = _DOT.sub(" ", out)
    out = _QUOTE.sub(" ", out)
    return _SPACE.sub(" ", out).strip()
