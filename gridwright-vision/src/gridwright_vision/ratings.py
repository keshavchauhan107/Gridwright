"""Ratings written next to symbols, parsed deterministically from the text the model read."""

from __future__ import annotations

import re
from typing import Any

_NUM = r"(\d+(?:[.,]\d+)?)"
_KV_RATIO = re.compile(rf"{_NUM}\s*/\s*{_NUM}(?:\s*/\s*{_NUM})?\s*k\s*v\b", re.I)
_KV = re.compile(rf"{_NUM}\s*k\s*v\b(?!\s*a)", re.I)
_V = re.compile(rf"(?<![\d.k/]){_NUM}\s*v\b", re.I)
_KVA = re.compile(rf"{_NUM}\s*(k|m)\s*va\b(?!\s*r)", re.I)
_KVAR = re.compile(rf"{_NUM}\s*(k|m)\s*va\s*r\b", re.I)
_KW = re.compile(rf"{_NUM}\s*(k|m)\s*w\b", re.I)
_AMP = re.compile(rf"(?<![/\d]){_NUM}\s*a(?:mp)?s?\b(?!\s*/)", re.I)
_LEN = re.compile(rf"{_NUM}\s*(km|m|mtrs?|meters?|metres?)\b", re.I)
_SQMM = re.compile(rf"{_NUM}\s*(?:sq\.?\s*mm|mm\s*2|mm²)", re.I)
_OPEN = re.compile(r"\b(N\s*/?\s*O\s*P?|NOP|NORMALLY\s+OPEN|OPEN)\b", re.I)
_CLOSED_HINT = re.compile(r"\bN\s*/\s*C\b|\bNORMALLY\s+CLOSED\b", re.I)
_PHASE1 = re.compile(r"\b(1\s*-?\s*ph(ase)?|single\s+phase|1Ø|1φ)\b", re.I)


def _f(s: str) -> float:
    return float(s.replace(",", "."))


def parse(text: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not text:
        return out
    t = " ".join(text.split())
    if m := _KV_RATIO.search(t):
        vals = [_f(g) for g in m.groups() if g]
        out["kv_ratio"] = vals
        out["kv"] = max(vals)
    elif m := _KV.search(t):
        out["kv"] = _f(m.group(1))
    elif m := _V.search(t):
        out["kv"] = round(_f(m.group(1)) / 1000, 4)
    if m := _KVA.search(t):
        out["kva"] = _f(m.group(1)) * (1000 if m.group(2).lower() == "m" else 1)
    if m := _KVAR.search(t):
        out["kvar"] = _f(m.group(1)) * (1000 if m.group(2).lower() == "m" else 1)
    if m := _KW.search(t):
        out["kw"] = _f(m.group(1)) * (1000 if m.group(2).lower() == "m" else 1)
    if m := _AMP.search(t):
        out["current_a"] = _f(m.group(1))
    if m := _SQMM.search(t):
        out["cross_section_mm2"] = _f(m.group(1))
    if m := _LEN.search(t):
        v, unit = _f(m.group(1)), m.group(2).lower()
        out["length_m"] = v * 1000 if unit == "km" else v
    if _OPEN.search(t) and not _CLOSED_HINT.search(t):
        out["normally_open"] = True
    if _PHASE1.search(t):
        out["phases"] = 1
    return out
