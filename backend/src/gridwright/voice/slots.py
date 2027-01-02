"""Slot resolvers: turn the words captured by a catalogue pattern into values (docs/voice-control.md section 5).

Every resolver returns ``None`` when it cannot resolve the words; the router then hands the utterance to the chat
unchanged, never a guessed action. Feeder names are matched against :class:`FeederIndex`, an in-memory index
refreshed in the background (``gridwright.voice.runtime``), so no database query runs per utterance.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from gridwright.voice.context import ScreenContext
from gridwright.voice.selectors import selected_refs, short

# ------------------------------------------------------------------------------------------------ numbers
_UNITS = {
    "zero": 0, "oh": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}  # fmt: skip
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
         "eighty": 80, "ninety": 90}  # fmt: skip
_SCALES = {"hundred": 100, "thousand": 1000}
_NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?")
_UNIT_WORDS = re.compile(r"\b(percent|per cent|pc|times|x|level|kw|mw|kva)\b")


def parse_number(raw: str | None) -> int | float | None:
    """``"20"``, ``"20 percent"``, ``"twenty"``, ``"twenty five"``, ``"two point five"``, ``"a hundred and fifty"``
    → number.

    Only one digit token alone or a grammatical English number is read (C3, 2026-12-20): "one fifty", "one five
    zero", "twelve fifteen", "20 30", "1 5" and "20 percent 30 percent" are ``None``, so the words go to the chat
    instead of a guessed sum.
    """
    if not raw:
        return None
    lowered = raw.lower().replace("%", " percent ")
    if len(_UNIT_WORDS.findall(lowered)) > 1:
        return None  # "20 percent 30 percent": two quantities, not one
    text = _UNIT_WORDS.sub(" ", lowered).strip()
    if _NUMBER.fullmatch(text):
        return _tidy(float(text))
    words = [w for w in re.split(r"[\s-]+", text) if w]
    if not words:
        return None
    if "point" in words:
        i = words.index("point")
        whole = _words_value(words[:i]) if i else 0
        digits = [_UNITS.get(w) for w in words[i + 1 :]]
        if whole is None or not digits or any(d is None or d > 9 for d in digits):
            return None
        return _tidy(float(f"{whole}." + "".join(str(d) for d in digits)))
    value = _words_value(words)
    return None if value is None else _tidy(float(value))


def _words_value(words: list[str]) -> int | None:
    """A grammatical number in words below a million, or ``None``.

    number := [multiplier "thousand" ["and"]] [multiplier "hundred" ["and"]] [below_hundred]
    multiplier := "a" | "an" | a unit or teen word (1-19); a bare "hundred" or "thousand" is 1 of it
    below_hundred := a unit, teen or tens word, or a tens word and a unit word below 10 ("twenty five")
    A digit token is a number only alone ("15"); next to another number word it is ``None``.
    """
    if len(words) == 1 and _NUMBER.fullmatch(words[0]):
        return int(float(words[0]))
    i, total, seen = 0, 0, False
    for scale, factor in (("thousand", 1000), ("hundred", 100)):
        multiplier: int | None = None
        step = 0
        if i < len(words) and words[i] == scale:
            multiplier, step = 1, 1
        elif i + 1 < len(words) and words[i + 1] == scale:
            word = words[i]
            multiplier = 1 if word in ("a", "an") else _UNITS.get(word)
            step = 2
        if multiplier is None or multiplier < 1:
            continue
        total += multiplier * factor
        i += step
        seen = True
        if i < len(words) and words[i] == "and":
            if i + 1 == len(words):
                return None
            i += 1
    rest = words[i:]
    if rest:
        value = _below_hundred(rest)
        if value is None:
            return None
        total += value
        seen = True
    return total if seen else None


def _below_hundred(words: list[str]) -> int | None:
    if len(words) == 1:
        return _UNITS.get(words[0], _TENS.get(words[0]))
    if len(words) == 2 and words[0] in _TENS and 0 < _UNITS.get(words[1], 0) < 10:
        return _TENS[words[0]] + _UNITS[words[1]]
    return None


def _tidy(value: float) -> int | float:
    return int(value) if value.is_integer() else value


def words_to_digits(tokens: list[str]) -> list[str]:
    """Spoken digits inside a code: "eight two six one" → 8 2 6 1, "eighty two" → 82 (tens and unit combine)."""
    out: list[str] = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t in _TENS:
            value = _TENS[t]
            if i + 1 < len(tokens) and tokens[i + 1] in _UNITS and _UNITS[tokens[i + 1]] < 10:
                value += _UNITS[tokens[i + 1]]
                i += 1
            out.append(str(value))
        elif t in _UNITS:
            out.append(str(_UNITS[t]))
        else:
            out.append(t)
        i += 1
    return out


def letters(text: str) -> str:
    """A name as its letters and digits; "FEEDER ONE" is "feeder1"."""
    return "".join(_name_words(text))


def names_in(text: str) -> set[str]:
    """Everything in the text that may be a name: "hill top 310" has Hilltop 310, but "as three" has no S3."""
    words = _name_words(text)
    ends = ((i, j) for i in range(len(words)) for j in range(i + 1, min(len(words), i + _LONGEST_NAME) + 1))
    return {"".join(words[i:j]) for i, j in ends}


def _name_words(text: str) -> list[str]:
    return words_to_digits(_TOKEN.findall(text.lower()))


# ------------------------------------------------------------------------------------------------ feeders
_TOKEN = re.compile(r"[a-z]+|\d+")
_LONGEST_NAME = 16  # words: a feeder's code, spelled out
# The strict feeder rule (docs/voice-control.md section 5, F5): a spoken feeder resolves only when the best candidate
# scores at least FEEDER_SCORE_MIN, leads the runner-up by FEEDER_MARGIN_MIN, and every spoken token is similar
# (FEEDER_TOKEN_MIN) to some token of its code, name or aliases. Anything else goes to the chat, where the agent asks.
FEEDER_SCORE_MIN = 0.8
FEEDER_MARGIN_MIN = 0.15
FEEDER_TOKEN_MIN = 0.8
_SIMILAR_CACHE_MAX = 4096
_SEPARATORS = {"underscore", "dash", "hyphen", "slash", "dot"}  # spoken punctuation inside a code
_FEEDER_STOP = {"feeder", "the", "number", "no", "code", "named", "called", "a", *_SEPARATORS}
FEEDER_POINTERS = {
    "", "this", "it", "here", "that", "this one", "that one", "this feeder", "that feeder", "the feeder",
    "current feeder", "the current feeder", "active feeder", "the active feeder", "selected feeder",
    "the selected feeder", "this network", "the network", "my feeder", "same feeder", "the same feeder",
}  # fmt: skip


@dataclass(frozen=True)
class FeederName:
    code: str
    name: str = ""
    aliases: tuple[str, ...] = ()


@dataclass
class _Entry:
    code: str
    name: str
    compacts: frozenset[str]
    tokens: frozenset[str]


def _norm(token: str) -> str:
    """Numbers without leading zeros ("008261" → "8261"), words unchanged."""
    return (token.lstrip("0") or "0") if token.isdigit() else token


def _tokens(text: str) -> list[str]:
    """Lower-case letter runs and digit runs, number words as digits: "ASHB_11KV_008261" → ashb 11 kv 8261,
    "FEEDER ONE" → feeder 1."""
    return [_norm(t) for t in words_to_digits(_TOKEN.findall(text.lower()))]


def _bigrams(word: str) -> set[str]:
    return {word[i : i + 2] for i in range(len(word) - 1)}


# What may be a feeder's code, alone in brackets or not.
_CODE = re.compile(
    r"(?P<before>\s*)(?P<open>\([`*]*)?(?<![\w-])(?P<code>[A-Za-z0-9][\w-]*\w)(?![\w-])(?(open)[`*]*\))"
)
# A number said with "and", after a word and not in front of a unit.
_IN_TWO = re.compile(
    r"\b([^\W\d_]+)\s+(\d{1,2}00)\s+and\s+(\d{1,2})\b(?!\s*(?:k|m)?(?:v|va|w|a|amps?|volts?|metres?|meters?)\b)",
    re.I,
)


@dataclass
class FeederIndex:
    """Feeder codes, names and aliases, tokenised once into inverted indexes, for matching spoken feeder names.

    Matching looks up tokens instead of scanning every feeder, so it stays at a few milliseconds for thousands of
    feeders.
    """

    entries: list[_Entry] = field(default_factory=list)
    _by_compact: dict[str, set[int]] = field(default_factory=dict, repr=False)
    _by_token: dict[str, set[int]] = field(default_factory=dict, repr=False)
    _words_by_bigram: dict[str, set[str]] = field(default_factory=dict, repr=False)
    _names: dict[str, str] = field(default_factory=dict, repr=False)
    _similar_cache: dict[str, tuple[tuple[str, float], ...]] = field(default_factory=dict, repr=False)

    @classmethod
    def build(cls, feeders: Iterable[FeederName]) -> FeederIndex:
        index = cls()
        for f in feeders:
            names = [n for n in (f.code, f.name, *f.aliases) if n]
            split = [_tokens(n) for n in names]
            # C8: the raw code with its leading zeros ("ashb11kv008261", said digit by digit) and the names with
            # Roman numerals as digits ("ASHBOURNE FDR-II" said "fdr two" or "fdr 2"). Spoken number words become
            # digits before matching, so the digit form covers both. These are exact forms only: they add no
            # tokens to the strict scoring, so "ASHB 1" still names no feeder.
            romans = [_romans_as_digits(t) for t in split]
            compacts = {"".join(t) for t in (*split, *romans)}
            compacts.add(re.sub(r"[^a-z0-9]", "", f.code.lower()))
            entry = _Entry(
                code=f.code,
                name=f.name,
                compacts=frozenset(compacts),
                tokens=frozenset(t for tokens in split for t in tokens),
            )
            i = len(index.entries)
            index.entries.append(entry)
            index._names.setdefault(f.code, f.name or f.code)
            for compact in entry.compacts:
                index._by_compact.setdefault(compact, set()).add(i)
            for token in entry.tokens:
                index._by_token.setdefault(token, set()).add(i)
                if not token.isdigit():
                    for gram in _bigrams(token):
                        index._words_by_bigram.setdefault(gram, set()).add(token)
        return index

    def __len__(self) -> int:
        return len(self.entries)

    def name_of(self, code: str) -> str | None:
        """The feeder's display name (its code when it has none), or ``None`` for an unknown code."""
        return self._names.get(code)

    def named(self, text: str) -> str:
        """The text with the feeders' names in place of their codes, which nobody wants to hear; "Hilltop 310 (its code)"
        loses the code."""

        def name(m: re.Match[str]) -> str:
            known = self._names.get(m["code"])
            return m[0] if known is None else "" if m["open"] else f"{m['before']}{known}"

        return _CODE.sub(name, text)

    def numbers_joined(self, text: str) -> str:
        """The text with "Hilltop 300 and 10", as speech recognition writes "three hundred and ten", as "Hilltop 310": only
        where a feeder is called that, for "100 and 63 kVA" are two sizes."""

        def joined(m: re.Match[str]) -> str:
            name = f"{m[1]} {int(m[2]) + int(m[3])}"
            return name if self.match(name) else m[0]

        return _IN_TWO.sub(joined, text)

    def match(self, spoken: str) -> str | None:
        """The feeder code ``spoken`` names, or ``None`` when nothing fits or more than one feeder might."""
        words = _TOKEN.findall(spoken.lower())
        raw = [_norm(t) for t in words_to_digits([w for w in words if w not in _FEEDER_STOP])]
        if not raw or not self.entries:
            return None
        # Said exactly: with every word ("A-BLOCK BIRCHWOOD" keeps its "a"), or without the filler words.
        spelled = [_norm(t) for t in words_to_digits([w for w in words if w not in _SEPARATORS])]
        # The digit-joined forms too: "a s h b eleven k v zero zero eight two six one" (C8).
        for tokens in (spelled, raw, _join_digits(spelled), _join_digits(raw)):
            exact = self._exact(tokens)
            if exact:
                return exact
        variants = [raw]
        joined = _join_digits(raw)  # "eight two six one" → 8261
        if joined != raw:
            variants.append(joined)
        for tokens in variants:
            found = self._strict(tokens)
            if found:
                return found
        return None

    def _exact(self, tokens: list[str]) -> str | None:
        """The whole code, name or alias, said exactly but spaced differently ("a s h b 11 kv 8261")."""
        hits = {self.entries[i].code for i in self._by_compact.get("".join(tokens), ())}
        return next(iter(hits)) if len(hits) == 1 else None

    def _strict(self, tokens: list[str]) -> str | None:
        """Score every feeder that shares a token with the spoken words; one clear, fully covered winner only.

        A feeder's score is the mean similarity of the spoken tokens to its best-matching tokens, weighted by
        token length (a token that matches none counts 0). Numbers must be equal, words similar
        (``SequenceMatcher`` ratio ≥ ``FEEDER_TOKEN_MIN``): "ASHB 1" names none of ASHBOURNE FDR-II, ASHBOURNE
        FDR FDR-I and ASHBOURNE -1 (no feeder has both a "ashb" and a "1"), so it is unresolved.
        """
        per_token: list[dict[int, float]] = []
        for t in tokens:
            best: dict[int, float] = {}
            for word, similarity in self._similar(t):
                for i in self._by_token.get(word, ()):
                    if similarity > best.get(i, 0.0):
                        best[i] = similarity
            per_token.append(best)
        weights = [len(t) for t in tokens]
        total = sum(weights)
        candidates = set().union(*per_token)
        if not candidates or not total:
            return None
        scored = sorted(
            (
                (sum(w * b.get(i, 0.0) for w, b in zip(weights, per_token, strict=True)) / total, i)
                for i in candidates
            ),
            reverse=True,
        )
        score, winner = scored[0]
        runner_up = scored[1][0] if len(scored) > 1 else 0.0
        covered = all(winner in b for b in per_token)
        if covered and score >= FEEDER_SCORE_MIN and score - runner_up >= FEEDER_MARGIN_MIN:
            return self.entries[winner].code
        return None

    def _similar(self, spoken: str) -> tuple[tuple[str, float], ...]:
        """Feeder tokens similar to one spoken token: the same number, or words with a ratio ≥ FEEDER_TOKEN_MIN."""
        cached = self._similar_cache.get(spoken)
        if cached is not None:
            return cached
        if spoken.isdigit() or len(spoken) < 2:
            found: tuple[tuple[str, float], ...] = ((spoken, 1.0),) if spoken in self._by_token else ()
        else:
            nearby = set().union(*(self._words_by_bigram.get(g, ()) for g in _bigrams(spoken)))
            matcher = SequenceMatcher(None, autojunk=False)
            matcher.set_seq2(spoken)  # the spoken token is analysed once
            pairs: list[tuple[str, float]] = []
            for word in nearby:
                matcher.set_seq1(word)
                if (
                    matcher.real_quick_ratio() >= FEEDER_TOKEN_MIN
                    and matcher.quick_ratio() >= FEEDER_TOKEN_MIN
                    and (ratio := matcher.ratio()) >= FEEDER_TOKEN_MIN
                ):
                    pairs.append((word, 1.0 if word == spoken else ratio))
            found = tuple(pairs)
        if len(self._similar_cache) >= _SIMILAR_CACHE_MAX:
            self._similar_cache.clear()
        self._similar_cache[spoken] = found
        return found


_ROMANS = {"ii": "2", "iii": "3", "iv": "4"}


def _romans_as_digits(tokens: list[str]) -> list[str]:
    """ "ashbourne fdr ii" → ashbourne fdr 2; "i" → 1 only after the first token (not the word "I")."""
    return [_ROMANS.get(t, "1" if t == "i" and n else t) for n, t in enumerate(tokens)]


def _join_digits(tokens: list[str]) -> list[str]:
    out: list[str] = []
    for t in tokens:
        if t.isdigit() and out and out[-1].isdigit():
            out[-1] = _norm(out[-1] + t)
        else:
            out.append(t)
    return out


# ------------------------------------------------------------------------------------------------ fixed maps
_ARTICLES = re.compile(r"^(?:the|a|an|my|this|that)\s+")
VIEW_WORDS = {
    "map": "geo", "geo": "geo", "geographic": "geo", "geographical": "geo", "map view": "geo", "geo view": "geo",
    "schematic": "schematic", "sld": "schematic", "single line": "schematic", "diagram": "schematic",
    "schematic view": "schematic", "single line view": "schematic", "line diagram": "schematic",
}  # fmt: skip
PANEL_WORDS = {
    "chat": "chat", "assistant": "chat", "conversation": "chat", "chat box": "chat", "agent": "chat",
    "chatbot": "chat", "chat bot": "chat",
    "drawer": "drawer", "sidebar": "drawer", "side bar": "drawer", "side panel": "drawer", "left panel": "drawer",
    "hierarchy": "hierarchy", "network hierarchy": "hierarchy", "tree": "hierarchy", "network tree": "hierarchy",
    "feeder list": "hierarchy", "feeders": "hierarchy",
    "layers": "layers", "layer": "layers", "map layers": "layers", "layer list": "layers",
    "search": "search", "search box": "search", "search bar": "search",
    "findings": "findings", "issues": "findings", "problems": "findings", "errors": "findings",
    "validation results": "findings", "warnings": "findings",
    "properties": "properties", "property": "properties", "details": "properties", "attributes": "properties",
    "toolbar": "map_toolbar", "tool bar": "map_toolbar", "map toolbar": "map_toolbar", "tools": "map_toolbar",
    "tool": "map_toolbar", "drawing tools": "map_toolbar", "map tools": "map_toolbar", "tools menu": "map_toolbar",
    "tools bar": "map_toolbar", "toolbox": "map_toolbar", "tool box": "map_toolbar",
    "help": "help", "help list": "help", "voice help": "help", "commands": "help", "voice commands": "help",
    "command list": "help", "list of commands": "help", "what can i say": "help", "what i can say": "help",
    "camera": "camera", "webcam": "camera", "web cam": "camera", "video": "camera", "video camera": "camera",
}  # fmt: skip
#: The camera goes on for words that name it, and for no others.
CAMERA_NAMED = re.compile(r"\b(?:camera|web ?cam|video)s?\b", re.I)
OVERLAY_WORDS = {
    "voltage": "voltage", "voltages": "voltage", "volts": "voltage", "voltage profile": "voltage",
    "loading": "loading", "loadings": "loading", "load": "loading", "overload": "loading", "overloads": "loading",
    "line loading": "loading",
    "voltage change": "delta_voltage", "voltage difference": "delta_voltage", "delta voltage": "delta_voltage",
    "loading change": "delta_loading", "delta loading": "delta_loading",
    "hosting": "hosting_kw", "hosting capacity": "hosting_kw", "pv hosting": "hosting_kw",
    "solar hosting": "hosting_kw", "hosting kw": "hosting_kw",
    "placements": "placements", "placement": "placements",
    "fault margin": "fault_margin", "protection margin": "fault_margin",
    "fault current": "fault_current", "fault level": "fault_current", "fault levels": "fault_current",
    "short circuit": "fault_current", "fault": "fault_current", "fault currents": "fault_current",
    "losses": "losses", "loss": "losses",
    "n 1": "n1_unserved", "n1": "n1_unserved", "contingency": "n1_unserved", "unserved load": "n1_unserved",
    "n1 unserved": "n1_unserved",
    "unbalance": "unbalance", "imbalance": "unbalance",
    "harmonics": "thd", "thd": "thd", "distortion": "thd",
    "interruptions": "interruptions", "reliability": "interruptions", "outages": "interruptions",
    "voltage dip": "voltage_dip", "voltage dips": "voltage_dip", "dip": "voltage_dip",
    "coordination": "coordination", "protection coordination": "coordination",
    "arc flash": "arc_flash", "incident energy": "arc_flash",
    "yearly losses": "yearly_losses", "annual losses": "yearly_losses",
    "island": "island", "islanding": "island", "microgrid": "island",
}  # fmt: skip
# Display names for `say` (the confirmation toast), as the UI shows them; actions keep the canonical values.
PANEL_NAMES = {"map_toolbar": "toolbar", "drawer": "side panel"}  # as their own buttons say
OVERLAY_NAMES = {
    "delta_voltage": "voltage change", "delta_loading": "loading change", "hosting_kw": "hosting capacity",
    "fault_margin": "fault margin", "fault_current": "fault current", "n1_unserved": "N-1 unserved load",
    "thd": "harmonics", "voltage_dip": "voltage dips", "arc_flash": "arc flash", "yearly_losses": "yearly losses",
    "coordination": "protection coordination", "island": "islanding",
}  # fmt: skip
_PERCENT = re.compile(r"\b(percent|per cent)\b")


# ------------------------------------------------------------------------------------------------ study types
# The agent model the rule planner answers as (gridwright.agents.service.BUILTIN_PLANNER; a test keeps them equal).
PLANNER_MODEL = "builtin::planner"


@dataclass(frozen=True)
class StudyType:
    """A Gridwright Study type as voice names it: the display name (`say`), the chat phrase, and whether the rule planner
    acts on that phrase (then the chat goes to ``builtin::planner``; otherwise to the user's model)."""

    name: str
    text: str
    planner: bool = True


# Gridwright Study ids (gridwright-study/src/gridwright_study/model.py StudyType). The chat phrase is fixed per type and checked against
# the rule planner (tests/unit/test_voice_router.py). Power flow is not here: "run a power flow" is study.load_flow.
STUDY_TYPES: dict[str, StudyType] = {
    "hosting_capacity": StudyType("hosting capacity", "a hosting capacity study"),
    "contingency_n1": StudyType("N-1 contingency", "an N-1 contingency study"),
    "losses_energy": StudyType("energy losses", "an energy losses study"),
    "protection_adequacy": StudyType("protection adequacy", "a protection adequacy study"),
    "protection_coordination": StudyType("protection coordination", "a protection coordination study"),
    "motor_starting": StudyType(
        "motor starting", "a motor starting study", planner=False
    ),  # needs kW and a node
    "microgrid_island": StudyType(
        "microgrid islanding", "a microgrid islanding study", planner=False
    ),  # a boundary
    "der_impact": StudyType("DER impact", "a DER impact study", planner=False),  # a DER size and place
    "bess_siting": StudyType("battery siting", "a battery siting study"),
    "capacitor_placement": StudyType("capacitor placement", "a capacitor placement study"),
    "voltage_regulation": StudyType("voltage regulation", "a voltage regulation study"),
    "unbalance": StudyType("unbalance", "an unbalance study"),
    "harmonics": StudyType("harmonics", "a harmonics study"),
    "reliability": StudyType("reliability", "a reliability study"),
    "arc_flash": StudyType("arc flash", "an arc flash study"),
    "yearly_energy": StudyType("yearly energy", "a yearly energy study"),
    "load_growth": StudyType("load growth", "a load growth study"),
}
# Spoken (normalised) study names; anything else is unresolved and goes to the chat (C6).
STUDY_WORDS = {
    "hosting capacity": "hosting_capacity", "hosting": "hosting_capacity", "pv hosting": "hosting_capacity",
    "solar hosting": "hosting_capacity", "pv hosting capacity": "hosting_capacity",
    "n minus one": "contingency_n1", "n minus 1": "contingency_n1", "n 1": "contingency_n1", "n1": "contingency_n1",
    "contingency": "contingency_n1", "n 1 contingency": "contingency_n1", "n minus one contingency": "contingency_n1",
    "losses": "losses_energy", "energy losses": "losses_energy", "energy loss": "losses_energy",
    "loss": "losses_energy",
    "short circuit": "protection_adequacy", "fault level": "protection_adequacy", "fault": "protection_adequacy",
    "protection": "protection_adequacy", "protection adequacy": "protection_adequacy",
    "fault current": "protection_adequacy",
    "protection coordination": "protection_coordination", "coordination": "protection_coordination",
    "relay coordination": "protection_coordination",
    "motor starting": "motor_starting", "motor start": "motor_starting",
    "microgrid": "microgrid_island", "island": "microgrid_island", "islanding": "microgrid_island",
    "microgrid islanding": "microgrid_island", "micro grid": "microgrid_island",
    "der impact": "der_impact", "pv impact": "der_impact", "solar impact": "der_impact",
    "battery siting": "bess_siting", "bess": "bess_siting", "bess siting": "bess_siting",
    "battery placement": "bess_siting",
    "capacitor placement": "capacitor_placement", "capacitor": "capacitor_placement",
    "voltage regulation": "voltage_regulation",
    "unbalance": "unbalance", "imbalance": "unbalance", "phase unbalance": "unbalance",
    "harmonics": "harmonics", "harmonic": "harmonics", "thd": "harmonics",
    "reliability": "reliability",
    "arc flash": "arc_flash",
    "yearly energy": "yearly_energy", "annual energy": "yearly_energy", "8760": "yearly_energy",
    "load growth": "load_growth",
}  # fmt: skip
_STUDY_SUFFIX = re.compile(r"\s+(study|studies|analysis|check)$")


def _bare(raw: str | None) -> str:
    text = (raw or "").strip().lower()
    while (stripped := _ARTICLES.sub("", text)) != text:
        text = stripped
    return text


# ------------------------------------------------------------------------------------------------ resolvers
@dataclass
class SlotEnv:
    """What a resolver may look at: the screen, and the names of the feeders and the substations."""

    context: ScreenContext
    feeders: FeederIndex
    substations: FeederIndex = field(default_factory=FeederIndex)

    def feeder_name(self, code: str) -> str:
        """The display name of a resolved feeder: the screen's name for the active one, else the index's."""
        if code == self.context.active_feeder and self.context.active_feeder_name:
            return self.context.active_feeder_name
        return self.feeders.name_of(code) or code


Resolver = Callable[[str | None, SlotEnv], Any]


def resolve_feeder(raw: str | None, env: SlotEnv) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    if env.context.active_feeder and text.lower() in {
        env.context.active_feeder.lower(),
        (env.context.active_feeder_name or "").lower(),
    }:
        return env.context.active_feeder
    return env.feeders.match(text)


def resolve_feeder_or_active(raw: str | None, env: SlotEnv) -> str | None:
    if (raw or "").strip().lower() in FEEDER_POINTERS:
        return env.context.active_feeder or None
    return resolve_feeder(raw, env)


def resolve_overlay(raw: str | None, env: SlotEnv) -> str | None:
    text = _bare(raw)
    for suffix in (" overlay", " colours", " colors", " results", " map"):
        text = text.removesuffix(suffix)
    if not text:
        return None
    current = env.context.overlay.name if env.context.overlay else None
    if current and text in {current.lower(), current.lower().replace("_", " "), "it", "that", "overlay"}:
        return current
    if text in OVERLAY_WORDS:
        return OVERLAY_WORDS[text]
    canonical = text.replace(" ", "_")
    return canonical if canonical in OVERLAY_WORDS.values() else None


# Words that name an overlay but are also network terms: "remove the load", "turn off the fault" or "clear the dip"
# sound like edits or studies, so hiding an overlay by name (overlay.clear_named) never takes them bare. "Hide the
# loading" or "hide the voltages" still work, and overlay.clear keeps "hide the overlay".
AMBIGUOUS_OVERLAY_WORDS = frozenset(
    {"load", "loads", "fault", "faults", "dip", "loss", "placement", "placements"}
)


def resolve_overlay_named(raw: str | None, env: SlotEnv) -> str | None:
    """Like ``overlay``, but refuses the bare words that double as network terms (see AMBIGUOUS_OVERLAY_WORDS)."""
    return None if _bare(raw) in AMBIGUOUS_OVERLAY_WORDS else resolve_overlay(raw, env)


def resolve_number(raw: str | None, env: SlotEnv) -> int | float | None:
    return parse_number(raw)


# Zoom has a unit (C2): a map level in the geo view, a percentage in the Schematic view (design 6.1). A number spoken
# in the other unit or view, or out of range, is unresolved and goes to the chat, where the agent can explain.
ZOOM_LEVEL_RANGE = (0, 22)
ZOOM_PERCENT_RANGE = (10, 800)


def resolve_zoom_level(raw: str | None, env: SlotEnv) -> int | float | None:
    if env.context.view not in (None, "geo") or _PERCENT.search((raw or "").lower()):
        return None
    value = parse_number(raw)
    low, high = ZOOM_LEVEL_RANGE
    return value if value is not None and low <= value <= high else None


def resolve_zoom_percent(raw: str | None, env: SlotEnv) -> int | float | None:
    if env.context.view != "schematic":
        return None
    value = parse_number(raw)
    low, high = ZOOM_PERCENT_RANGE
    return value if value is not None and low <= value <= high else None


def resolve_view(raw: str | None, env: SlotEnv) -> str | None:
    return VIEW_WORDS.get(_bare(raw))


def resolve_panel(raw: str | None, env: SlotEnv) -> str | None:
    text = _bare(raw)
    for suffix in (" panel", " tab", " pane", " window"):
        text = text.removesuffix(suffix)
    panel = PANEL_WORDS.get(text)
    return panel if panel != "camera" or env.context.camera else None


def resolve_text(raw: str | None, env: SlotEnv) -> str | None:
    text = (raw or "").strip()
    return text or None


def resolve_study(raw: str | None, env: SlotEnv) -> str | None:
    """The study whose overlay is on screen, else the last study run (needs no words)."""
    return env.context.study_id


def resolve_study_type(raw: str | None, env: SlotEnv) -> str | None:
    """A spoken study name → its Gridwright Study id ("n minus one" → contingency_n1); unknown names are ``None``."""
    text = _STUDY_SUFFIX.sub("", _bare(raw))
    return STUDY_WORDS.get(text)


_STATION_WORDS = re.compile(r"\b(?:sub ?-?stations?|stations?|s/s)\b", re.I)


def resolve_substation(raw: str | None, env: SlotEnv) -> str | None:
    """A substation's code, by the strict rule for feeder names."""
    return env.substations.match(_STATION_WORDS.sub(" ", raw or ""))


def resolve_camera(raw: str | None, env: SlotEnv) -> str | None:
    """The browser has a camera (needs no words)."""
    return env.context.camera


def resolve_camera_on(raw: str | None, env: SlotEnv) -> str | None:
    """The camera is on (needs no words)."""
    return env.context.camera if env.context.camera == "on" else None


def resolve_selected(raw: str | None, env: SlotEnv) -> str | None:
    """The one selected element, as a ref ("zoom to it"; needs no words); ``None`` with none or several selected."""
    refs = selected_refs(env.context)
    return refs[0] if len(refs) == 1 else None


RESOLVERS: dict[str, Resolver] = {
    "feeder": resolve_feeder,
    "feeder_or_active": resolve_feeder_or_active,
    "overlay": resolve_overlay,
    "overlay_named": resolve_overlay_named,
    "number": resolve_number,
    "zoom_level": resolve_zoom_level,
    "zoom_percent": resolve_zoom_percent,
    "view": resolve_view,
    "panel": resolve_panel,
    "text": resolve_text,
    "study": resolve_study,
    "study_type": resolve_study_type,
    "selected": resolve_selected,
    "substation": resolve_substation,
    "camera": resolve_camera,
    "camera_on": resolve_camera_on,
}
# Resolvers whose slot also gets a ``<slot>_name`` (the display name) for `say` ("Opening {feeder_name}").
FEEDER_RESOLVERS = frozenset({"feeder", "feeder_or_active"})
NUMBER_RESOLVERS = frozenset({"number", "zoom_level", "zoom_percent"})
# Derived slots: a resolved slot also offers "{<slot>_<extra>}" in templates ("{feeder_name}", "{study_text}"). A
# `model` that is exactly "{study_model}" takes the model the study type asks for (None: the user's model).
SLOT_EXTRAS: dict[str, tuple[str, ...]] = {
    "feeder": ("name",),
    "feeder_or_active": ("name",),
    "study_type": ("name", "text", "model"),
    "selected": ("name",),
}


def slot_extras(resolver: str, value: Any, env: SlotEnv) -> dict[str, Any]:
    """The derived values of one resolved slot, keyed by extra name (see ``SLOT_EXTRAS``)."""
    if resolver in FEEDER_RESOLVERS:
        return {"name": env.feeder_name(value)}
    if resolver == "study_type":
        study = STUDY_TYPES[value]
        return {"name": study.name, "text": study.text, "model": PLANNER_MODEL if study.planner else None}
    if resolver == "selected":
        item = env.context.selected or env.context.selection[0]
        return {"name": item.label or short(item.id)}
    return {}


def display_value(resolver: str, value: Any, raw: str | None) -> Any:
    """How a resolved slot reads in `say`: panel, overlay and study display names, a number with the unit spoken."""
    if resolver == "panel":
        return PANEL_NAMES.get(value, value)
    if resolver == "overlay":
        return OVERLAY_NAMES.get(value, str(value).replace("_", " "))
    if resolver == "study_type":
        return STUDY_TYPES[value].name
    if resolver in NUMBER_RESOLVERS and _PERCENT.search((raw or "").lower()):
        return f"{value} percent"
    return value
