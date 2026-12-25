"""Read ratings and identifiers from the text planners write next to symbols.

``parse_ratings("DT-3 25 KVA 11/0.433 kV")`` -> ``{"name": "DT-3", "kva": 25.0, "kv": 11.0, "kv_secondary": 0.433}``.
Handwriting read by OCR or a vision model is noisy, so the patterns accept common variants
(``KVA``/``kVA``/``K.V.A``, ``sq mm``/``sqmm``/``mm2``/``mm²``, ``N/O``/``NOP``) and never guess a value that is
not written.
"""

from __future__ import annotations

import re
from typing import Any

_NUM = r"(\d+(?:[.,]\d+)?)"
_KVA = re.compile(_NUM + r"\s*(M|K)\.?\s*V\.?\s*A\b(?!\s*R)", re.I)
_KW = re.compile(_NUM + r"\s*(M|K)\.?\s*W\b", re.I)
_KVAR = re.compile(_NUM + r"\s*K\.?\s*V\.?\s*A\.?\s*R\b", re.I)
_KV_RATIO = re.compile(_NUM + r"\s*(?:K\.?V)?\s*/\s*" + _NUM + r"\s*K\.?\s*V\b", re.I)
_KV = re.compile(_NUM + r"\s*K\.?\s*V\b(?!\s*A)", re.I)
_SQMM = re.compile(_NUM + r"\s*(?:SQ\.?\s*MM|SQMM|MM\s*2|MM²|SQ\.?\s*M\.?M\.?)", re.I)
_AMPS = re.compile(_NUM + r"\s*A(?:MPS?)?\b", re.I)
_LENGTH = re.compile(_NUM + r"\s*(KM|MTRS?|METERS?|METRES?|M)\b", re.I)
_OPEN = re.compile(r"\b(N\s*/\s*O|NOP|N\.O\.|NORMALLY\s+OPEN|OPEN)\b", re.I)
_CLOSED = re.compile(r"\b(N\s*/\s*C|N\.C\.|NORMALLY\s+CLOSED|CLOSED)\b", re.I)
_ONE_PHASE = re.compile(r"\b(1\s*-?\s*PH(?:ASE)?|1\s*P|SINGLE\s+PHASE|1Ø|1PH)\b", re.I)
_THREE_PHASE = re.compile(r"\b(3\s*-?\s*PH(?:ASE)?|3\s*P|THREE\s+PHASE|3Ø|3PH)\b", re.I)
_MATERIAL = re.compile(r"\b(AL|ALU|CU|COPPER|XLPE|PILC|HTABC|ABC|DOG|RABBIT|WEASEL|RACCOON|PANTHER)\b", re.I)
_IDENT = re.compile(r"\b([A-Z]{1,6}-?\d{1,4}[A-Z]?)\b")  # DT-3, RMU2, CB-1A (no space inside)


def _f(text: str) -> float:
    return float(text.replace(",", "."))


def parse_ratings(text: str | None) -> dict[str, Any]:
    """Electrical values written in ``text``. Keys: kva, kv, kv_secondary, size_sqmm, rated_a, length_m,
    kvar, normal_open, phases, material, name. Missing keys mean "not written"."""
    if not text:
        return {}
    t = " ".join(text.replace("\n", " ").split())
    out: dict[str, Any] = {}
    if m := _KVAR.search(t):
        out["kvar"] = _f(m.group(1))
    if m := _KVA.search(t):
        out["kva"] = _f(m.group(1)) * (1000 if m.group(2).upper() == "M" else 1)
    elif m := _KW.search(t):
        out["kva"] = _f(m.group(1)) * (1000 if m.group(2).upper() == "M" else 1)
        out["kva_from_kw"] = True
    if m := _KV_RATIO.search(t):
        out["kv"], out["kv_secondary"] = _f(m.group(1)), _f(m.group(2))
    elif m := _KV.search(t):
        out["kv"] = _f(m.group(1))
    if m := _SQMM.search(t):
        out["size_sqmm"] = _f(m.group(1))
    rest = _SQMM.sub(" ", _KV_RATIO.sub(" ", _KV.sub(" ", _KVA.sub(" ", t))))
    if m := _AMPS.search(rest):
        out["rated_a"] = _f(m.group(1))
    if m := _LENGTH.search(rest):
        value = _f(m.group(1))
        out["length_m"] = value * 1000 if m.group(2).upper() == "KM" else value
    if _OPEN.search(t):
        out["normal_open"] = True
    elif _CLOSED.search(t):
        out["normal_open"] = False
    if _ONE_PHASE.search(t):
        out["phases"] = 1
    elif _THREE_PHASE.search(t):
        out["phases"] = 3
    if m := _MATERIAL.search(t):
        out["material"] = m.group(1).upper()
    names = t.upper()
    for pattern in (_KVAR, _KVA, _KW, _KV_RATIO, _KV, _SQMM, _AMPS, _LENGTH):
        names = pattern.sub(" ", names)
    if m := _IDENT.search(names):
        out["name"] = m.group(1)
    return out


def first_line(text: str | None) -> str | None:
    if not text:
        return None
    line = text.strip().splitlines()[0].strip() if text.strip() else ""
    return line[:80] or None
