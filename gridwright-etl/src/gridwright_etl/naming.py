"""Codes in the platform's patterns, made from a utility's own names and numbers."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable


def slug(text: str) -> str:
    """``Neighbour Energía S.A.`` -> ``NEIGHBOUR_ENERGIA_S_A``."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Z0-9]+", "_", plain.upper()).strip("_")


def feeder_code(substation: str, kv: float, circuit: str) -> str:
    """``RVS-13.8KV-000012`` from circuit ``RV12``: the platform's code pattern with the utility's number."""
    digits = re.sub(r"\D", "", circuit)[-6:]
    prefix = re.sub(r"[^A-Z0-9]", "", substation.upper()) or "FDR"
    return f"{prefix}-{kv:g}KV-{int(digits or 0):06d}"


def free_code(wanted: str, taken: Iterable[str]) -> str:
    """``wanted``, or the next free number from 900001 when two circuits have the same digits."""
    used = set(taken)
    number, head = 900_000, wanted.rsplit("-", 1)[0]
    while wanted in used:
        number += 1
        wanted = f"{head}-{number:06d}"
    return wanted
