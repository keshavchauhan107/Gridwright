"""Sizes as they are said and shown: "630 kVA", "one and a half kilometres", 1,000."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from typing import Any

from gridwright.domain.enums import DeviceType
from gridwright.voice.normalise import units_written
from gridwright.voice.slots import parse_number

# What a unit word means: the unit sizes are kept in, and how many of it one of the word is.
_UNITS: dict[str, tuple[str, float]] = {
    **dict.fromkeys(
        ("kva", "kilovolt-amp", "kilovolt-amps", "kilovolt-ampere", "kilovolt-amperes"), ("kVA", 1.0)
    ),
    "mva": ("kVA", 1000.0),
    **dict.fromkeys(("a", "amp", "amps", "ampere", "amperes"), ("A", 1.0)),
    "ka": ("A", 1000.0),
    **dict.fromkeys(("kw", "kilowatt", "kilowatts"), ("kW", 1.0)),
    **dict.fromkeys(("mw", "megawatt", "megawatts"), ("kW", 1000.0)),
    **dict.fromkeys(("kvar", "kvars"), ("kvar", 1.0)),
    "mvar": ("kvar", 1000.0),
    **dict.fromkeys(("kwh", "kilowatt-hour", "kilowatt-hours"), ("kWh", 1.0)),
    **dict.fromkeys(("mwh", "megawatt-hour", "megawatt-hours"), ("kWh", 1000.0)),
    **dict.fromkeys(("m", "metre", "metres", "meter", "meters"), ("m", 1.0)),
    **dict.fromkeys(("km", "kilometre", "kilometres", "kilometer", "kilometers"), ("m", 1000.0)),
    **dict.fromkeys(("ft", "foot", "feet"), ("m", 0.3048)),
}
# The unit words of two letters and more, for a search in what was said.
UNIT_WORDS = "|".join(sorted((u.replace("-", "[ -]") for u in _UNITS if len(u) > 1), key=len, reverse=True))
# What each type is rated in; everything else in amperes.
_RATED_IN = {
    DeviceType.TRANSFORMER: "kVA",
    DeviceType.SPOT_LOAD: "kVA",
    DeviceType.SHUNT_CAPACITOR: "kvar",
    DeviceType.PV: "kW",
    DeviceType.BESS: "kW",
    DeviceType.GENERATOR: "kW",
}
_DIGITS = re.compile(r"^\s*(-?\d[\d,]*(?:\.\d+)?|-?\.\d+)\s*(?:([a-z][a-z-]*)\b)?", re.I)
_TWO_WORDS = re.compile(r"(?<=volt|watt)\s+(?=amp|hour)")  # "kilowatt hours"
# Numbers and sizes inside a text. The 2 of "mm2" is no number, and "77.2,28.6" are two.
_NUMBER = re.compile(r"(?<![a-z\d])(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?|[a-z]+", re.I)
_LONGEST_NUMBER = 6  # words: "one hundred and twenty five"
SIZE = re.compile(rf"\d[\d,]*(?:\.\d+)?\s*(?:{UNIT_WORDS}|m)\b", re.I)
_HALF = re.compile(r"^(?:(?P<whole>.+?) and )?(?:a )?half(?: an?)?$")


def rated_in(dtype: DeviceType) -> str:
    """The unit a type's size is given in: kVA, kW, kvar or A."""
    return _RATED_IN.get(dtype, "A")


def quantity(value: Any, unit: Any = None) -> tuple[float, str | None] | None:
    """A size as it was said -> (value, unit) in kVA, A, kW, kvar, kWh or m: ``"630 kVA"``, ``"1.5 km"``, ``"a hundred
    amps"``, ``75`` with ``unit="kVA"``. The unit is None when none was said; no size at all is None."""
    amount, word = _read(value)
    if amount is None or not math.isfinite(amount):
        return None
    if not word and isinstance(unit, str):
        word = unit.strip().lower()
    known, factor = _UNITS.get(word, (None, 1.0))
    return amount * factor, known


def after_size(text: str) -> str:
    """What follows a size in figures: ", and put it at the breaker" after "60 kVA"."""
    plain = _plain(text)
    match = _DIGITS.match(plain)
    return plain[match.end() :] if match else ""


def numbers(text: str) -> set[float]:
    """The numbers in a text, as digits or spelled out."""
    words = _NUMBER.findall(text.lower())
    found: set[float] = set()
    for i, word in enumerate(words):
        if word[0].isdigit():
            found.add(float(word.replace(",", "")))
            continue
        for j in range(i + 1, min(len(words), i + _LONGEST_NUMBER) + 1):
            if (n := parse_number(" ".join(words[i:j]))) is not None:
                found.add(float(n))
    return found


def sizes(text: str) -> set[tuple[float, str | None]]:
    """The amounts with a unit in a text, as :func:`quantity` reads them."""
    return {size for said in SIZE.findall(text) if (size := quantity(said)) is not None}


def _plain(text: str) -> str:
    return _TWO_WORDS.sub("-", units_written(text).strip().lower())


def _read(value: Any) -> tuple[float | None, str]:
    if isinstance(value, int | float) and not isinstance(value, bool):
        return float(value), ""
    if not isinstance(value, str):
        return None, ""
    text = _plain(value)
    if match := _DIGITS.match(text):
        return float(match.group(1).replace(",", "")), match.group(2) or ""
    words = text.split()
    if len(words) == 2 and words[0] in ("a", "an") and words[1] in _UNITS:  # "a kilometre"
        return 1.0, words[1]
    word = words.pop() if len(words) > 1 and words[-1] in _UNITS else ""
    said = " ".join(words)
    if half := _HALF.match(said):  # "half a kilometre", "one and a half km"
        whole = parse_number(half["whole"]) if half["whole"] else 0
        return (None if whole is None else float(whole) + 0.5), word
    amount = parse_number(said)
    return (None if amount is None else float(amount)), word


def number(value: float) -> str:
    """A number as it is shown: ``1000.0`` -> ``1,000``, ``112.50`` -> ``112.5``."""
    if float(value).is_integer():
        return f"{int(value):,}"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def same_size(value: float | None, wanted: float) -> bool:
    return value is not None and abs(value - wanted) <= max(0.05, 0.005 * wanted)


def listed(names: Sequence[str], word: str = "and") -> str:
    """``A``, ``A and B``, ``A, B and C``."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} {word} {names[-1]}"


def plural(name: str) -> str:
    if name.endswith("y") and name[-2:-1] not in "aeiou":
        return name[:-1] + "ies"
    return name + ("es" if name.endswith(("ch", "s")) else "s")


def article(name: str) -> str:
    return f"an {name}" if name[:1].lower() in "aeiou" else f"a {name}"
