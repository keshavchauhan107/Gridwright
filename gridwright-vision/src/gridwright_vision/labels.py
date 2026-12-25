"""What the writing next to a symbol says about it: the designation (``VCB-3``) and the class it names.

Used by the local reader (a keyword votes with the shape) and by the rule checks (a label that names another
class than the symbol was read as is flagged for review).
"""

from __future__ import annotations

import re
from collections import defaultdict

from gridwright_vision import catalogue

# rating words that say nothing about the symbol class
_UNIT_WORDS = {"KVA", "MVA", "KW", "KVAR", "HP", "SQ MM", "MM2", "3C", "LINE", "FROM", "INCOMING", "E", "G", "M"}
# look-alike families: a keyword inside the same family overrides the shape (the shape cannot tell them apart)
FAMILIES = (
    {"breaker", "recloser", "meter", "rmu"},
    {"disconnector", "load_break_switch", "sectionaliser"},
    {"transformer", "voltage_transformer", "current_transformer"},
    {"source", "generator", "motor", "relay", "meter"},
    {"surge_arrester", "fuse", "earth"},
)


def _keyword_table() -> dict[str, str]:
    seen: dict[str, set[str]] = defaultdict(set)
    for s in catalogue.SYMBOLS.values():
        for w in s.synonyms:
            if len(w) >= 2 and w not in _UNIT_WORDS:
                seen[w.upper()].add(s.name)
    return {w: next(iter(c)) for w, c in seen.items() if len(c) == 1}


KEYWORDS = _keyword_table()
_NAME = re.compile(r"^([A-Za-z][A-Za-z0-9/]*)((?:[- ]?\d+[A-Za-z]?)?)")
_UNIT_AFTER = re.compile(r"(?i)^(k?v|k?va|mva|kvar|a|amp|kw|mw|mm|sq|km|m|hp)\b")


def keyword_class(text: str) -> str | None:
    """The class a designation names (``VCB-3`` -> breaker), or None when it names none or several."""
    t = text.upper()
    for phrase in sorted((k for k in KEYWORDS if " " in k), key=len, reverse=True):
        if phrase in t:
            return KEYWORDS[phrase]
    found = []
    for word in re.split(r"[\s,;:()]+", t):
        if not word:
            continue
        alpha = re.match(r"[A-Z/]+[0-9]?", word)
        for cand in (word, alpha.group(0) if alpha else "", re.sub(r"[-\d]+$", "", word)):
            if cand in KEYWORDS:
                found.append(KEYWORDS[cand])
                break
    return found[0] if found and all(f == found[0] for f in found) else None


def designation(text: str) -> str | None:
    m = _NAME.match(text.strip())
    if not m or not any(ch.isalpha() for ch in m.group(1)) or m.group(1).upper() in _UNIT_WORDS:
        return None
    name, num = m.group(1), m.group(2)
    rest = text.strip()[len(name + num) :].lstrip()
    if num and ((rest[:1] and rest[:1] in "/.") or _UNIT_AFTER.match(rest)):
        num = ""  # "GRID 33/11 kV": the number is a rating, not part of the name
    if re.fullmatch(r"\s\d+[AVW]", num, re.IGNORECASE):
        num = ""  # "VCB 630A": a current rating
    return (name + num).strip() or None


def family(a: str, b: str) -> bool:
    """Look-alikes: symbols a shape alone cannot tell apart."""
    return a == b or any(a in f and b in f for f in FAMILIES)
