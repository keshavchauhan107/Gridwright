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
