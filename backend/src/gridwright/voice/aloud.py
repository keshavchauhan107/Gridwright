"""What the app says aloud, and how it is written for the ear (docs/voice-agent.md section 9).

``aloud`` turns a line written for the screen into one a voice reads well: "Added TR-2, 250 kVA, at S3" becomes "Added
T R 2, 250 k V A, at S 3." ``gist`` takes the sentences worth hearing from a chat answer: the first two, and the question
at its end. ``spoken`` picks what of a decision is said at all. Everything is done by code, so no model call is spent on it
and a figure is never reworded.
"""

from __future__ import annotations

import re

from gridwright.voice.models import VoiceDecision

GIST_SENTENCES = 2
GIST_MAX = 260  # characters: some 15 seconds
MORE_IN_CHAT = "The details are in the chat."
WAIT = "One moment."

# Units after a number, as they are said: one, and several. Longer symbols come first.
_UNITS: tuple[tuple[str, str, str], ...] = (
    (r"kVArh", "kilovar hour", "kilovar hours"),
    (r"[kK]V[Aa][Rr]|kvar", "kilovar", "kilovars"),
    (r"M(?:VAr|var)", "megavar", "megavars"),
    (r"kVA", "k V A", "k V A"),
    (r"MVA", "M V A", "M V A"),
    (r"kWh", "kilowatt hour", "kilowatt hours"),
    (r"MWh", "megawatt hour", "megawatt hours"),
    (r"kWp", "kilowatt peak", "kilowatts peak"),
    (r"kV", "k V", "k V"),
    (r"kW", "kilowatt", "kilowatts"),
    (r"MW", "megawatt", "megawatts"),
    (r"kA", "kiloamp", "kiloamps"),
    (r"km", "kilometre", "kilometres"),
    (r"mm(?:²|2|\^2)|sq\.? ?mm", "square millimetre", "square millimetres"),
    (r"m(?:²|2|\^2)", "square metre", "square metres"),
    (r"mm", "millimetre", "millimetres"),
    (r"cm", "centimetre", "centimetres"),
    (r"ms", "millisecond", "milliseconds"),
    (r"Hz", "hertz", "hertz"),
    (r"°C", "degree", "degrees"),
    (r"°", "degree", "degrees"),
    (r"%", "percent", "percent"),
    (r"p\.?u\.?", "per unit", "per unit"),
    (r"V", "volt", "volts"),
    (r"A", "amp", "amps"),
    (r"W", "watt", "watts"),
    (r"m", "metre", "metres"),
    (r"h", "hour", "hours"),
    (r"s", "second", "seconds"),
)
# Not the number of an id: "N 12 A".
_AMOUNT = re.compile(
    r"(?<![\w.])(?<!(?<!\w)[A-Z] )(?P<n>\d+(?:\.\d+)?)(?:(?P<to> to )(?P<m>\d+(?:\.\d+)?))? ?"
    rf"(?:{'|'.join(f'(?P<u{i}>{u[0]})' for i, u in enumerate(_UNITS))})(?![\w²])"
    # "a 50 A fuse" is one of 50 amp, "50 A at the breaker" are 50 amps
    r"(?P<of> (?!(?:of|and|or|at|to|in|is|are|was|each|long|from|with|on|per|for|more|less|left|away|above|below|over|under|"
    r"between|after|before|by|now|than|as|but|if|when|that|which|the|an?|apart|total|open|closed)\b)(?=[a-z]))?"
)
_UNIT_ALONE = re.compile(r"(?<![\w.])(?:(kVA|MVA|kV)|(kWh)|(kW)|(k[Vv][Aa]r))(?![\w])")
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_RANGE = re.compile(  # "0.95-1.05", not "2026-12-27"
    r"(?<=\d)\s*[\u2013\u2014]\s*(?=\d)|(?<=\d)-(?=\d)(?!\d\d-\d)(?<!\d{4}-\d\d-)"
)
# An element's id or a code: "TR-7", "DT12", "S3", "BRK-1", "TR 7", "N12A". Not a size ("250kVA") or a word ("BUS 1").
_CODE = re.compile(r"(?<![\w.])([A-Z]{1,4})[-_ ]?(\d+)([A-Z]?)(?![\w%²])")
_CAPITALS = re.compile(r"(?<![\w.])[A-Z]{2,}(?: [A-Z]{2,})*(?!\w)")
# Short words in capitals that are words, or are said in a way of their own.
_SAID_AS = {
    "AAAC": "triple A C",
    "ACSR": "A C S R",
    "BESS": "battery",
    "BUS": "bus",
    "OK": "okay",
    "NO": "no",
    "ON": "on",
    "OFF": "off",
    "OPEN": "open",
    "TO": "to",
    "OF": "of",
    "AND": "and",
    "THE": "the",
    "RMU": "R M U",
    "LINE": "line",
    "MAIN": "main",
    "LOAD": "load",
    "ID": "I D",
    "AC": "A C",
}
# Capitals up to this length are read letter by letter, unless they stand in a name ("FEEDER ONE"); longer ones as a word
# when they have a vowel.
_LETTERS_ONLY = 3
_SIGNS = (
    (re.compile(r"(?<=\d)(\s?\w*)\s*(?:→|->|=>)\s*(?=\d)"), r"\1 to "),
    (re.compile(r"\s*(?:→|->|=>)\s*"), ", "),
    (re.compile(r"\s*(?:≥|>=)\s*"), " at least "),
    (re.compile(r"\s*(?:≤|<=)\s*"), " at most "),
    (re.compile(r"\s*±\s*"), " plus or minus "),
    (re.compile(r"\s*≈\s*|(?<!\w)~\s*(?=\d)"), " about "),
    (re.compile("\\s*\N{MULTIPLICATION SIGN}\\s*|(?<=\\d) ?x ?(?=\\d)"), " times "),
    (re.compile(r"\s+=\s+"), " is "),
    (re.compile(r"\s*&\s*"), " and "),
    (re.compile(r"(?<![\d.])([1-4])/0(?![\d.])"), r"\1 ought"),  # a conductor's size
    (re.compile(r"(?<=\d)\s*/\s*(?=\d)"), " and "),  # 11/0.4 kV
    (re.compile(r"(?<=\w)/(?=\w)"), " or "),
)

_VOWEL = re.compile(r"[AEIOUY]")

_FENCE = re.compile(r"^(```|~~~).*?^\1[^\n]*$|^(?:```|~~~).*\Z", re.S | re.M)
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"<?https?://\S+>?")
_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
_MARKS = re.compile(r"(\*\*|__|~~)(?=\S)(.+?)(?<=\S)\1|(?<![\w*])([*_])(?=\S)(.+?)(?<=\S)\3(?![\w*])", re.S)
_ITEM = re.compile(r"^\s*(?:[-*+•]|\d{1,2}[.)])\s+")
_SENTENCE = re.compile(r"(?<=[.!?…।])[\"')\]]*\s+(?=[\"'(\[]*[^\sa-z])")
_PICTURES = re.compile("[\u2190-\u21ff\u2300-\u23ff\u2500-\u27bf\u2b00-\u2bff\ufe0f\U0001f000-\U0001faff]")


def aloud(text: str) -> str:
    """A line for the screen, written for the ear. Doing it twice changes nothing more."""
    text = _LINK.sub(r"\1", text.replace("`", ""))
    text = _URL.sub("", text)
    text = re.sub(r"\s+·\s+", ". ", text)  # several steps in one line
    text = _THOUSANDS.sub("", text)
    text = _RANGE.sub(" to ", text)
    for sign, word in _SIGNS:
        text = sign.sub(word, text)
    text = _PICTURES.sub(" ", text)
    text = _AMOUNT.sub(_amount, text)
    text = _UNIT_ALONE.sub(_unit, text)
    text = re.sub(r"\s*\(([^()]*)\)", _aside, text)
    text = _CODE.sub(_code, text)
    text = _CAPITALS.sub(_capitals, text)
    text = _ended(_tidy(text))
    return text[:1].upper() + text[1:]


def _amount(m: re.Match[str]) -> str:
    unit = next(u for i, u in enumerate(_UNITS) if m[f"u{i}"])
    several = not m["of"] and (m["to"] or float(m["n"]) != 1)
    return f"{m['n']}{m['to'] or ''}{m['m'] or ''} {unit[2] if several else unit[1]}{m['of'] or ''}"


def _unit(m: re.Match[str]) -> str:
    return " ".join(m[1]) if m[1] else "kilowatt hours" if m[2] else "kilowatts" if m[3] else "kilovars"


def _aside(m: re.Match[str]) -> str:
    """What stands in brackets goes on after a comma."""
    inner = m[1].strip()
    return f", {inner}" if inner else ""


def _code(m: re.Match[str]) -> str:
    letters, digits, tail = m.groups()
    # a long number is read digit by digit, like the number of a pole
    number = digits if len(digits) < 5 else " ".join(digits)
    said = _SAID_AS.get(letters) if len(letters) >= _LETTERS_ONLY else None
    return " ".join([said or " ".join(letters), number, *tail])


def _capitals(m: re.Match[str]) -> str:
    words = m[0].split()
    named = any(len(w) > _LETTERS_ONLY and w not in _SAID_AS and _VOWEL.search(w) for w in words)
    return " ".join(_said(w, named) for w in words)


def _said(word: str, named: bool) -> str:
    if word in _SAID_AS:
        return _SAID_AS[word]
    shortest = _LETTERS_ONLY if named else _LETTERS_ONLY + 1
    if len(word) < shortest or not _VOWEL.search(word):
        return " ".join(word)
    return word.capitalize()  # "RIVERSIDE": a name in capitals


def _tidy(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip(" -\N{EN DASH}\N{EM DASH}*_#>|")
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", text)
    return re.sub(r"[,;:]\s*([.!?])", r"\1", text)


def _ended(text: str) -> str:
    """With a full stop: the voice then lets the sentence fall."""
    return text if not text or re.search(r"[.!?…।][\"')]*$", text) else f"{text.rstrip(' ,;:')}."


def gist(markdown: str) -> str:
    """What to hear of a chat answer: its first sentences, that there is more to read, and the question it ends with.
    Tables, lists, code and headings are for the eye."""
    text = _FENCE.sub("\n", markdown.replace("\r\n", "\n"))
    prose: list[str] = []
    skipped = text.count("\n|") > 1 or len(text) < len(markdown.strip()) - 20
    for block in re.split(r"\n\s*\n|\n(?=\s*(?:[-*+•#>|]|\d{1,2}[.)]\s))", text):
        line = _plain(block)
        if not re.search(r"\w", line):
            continue
        if re.match(r"\s*(?:#|\||[-*_]{3,}\s*$)", block):
            skipped = skipped or block.lstrip().startswith("|")
        elif _ITEM.match(block):
            skipped = True
        else:
            prose.append(line)
    if not prose:  # nothing but a list: its first points
        items = [_plain(_ITEM.sub("", b)) for b in text.splitlines() if _ITEM.match(b)]
        prose, skipped = items[:GIST_SENTENCES], len(items) > GIST_SENTENCES
    sentences = [s.strip() for line in prose for s in _SENTENCE.split(_ended(line)) if s.strip()]
    asked = [sentences.pop()] if sentences and sentences[-1].endswith("?") else []
    said = sentences[:1]
    for sentence in sentences[1:GIST_SENTENCES]:
        if len(" ".join([*said, sentence])) <= GIST_MAX:
            said.append(sentence)
    more = skipped or len(" ".join(sentences[len(said) :])) > 80
    return " ".join(aloud(s) for s in (*said, *([MORE_IN_CHAT] if said and more else []), *asked))


def _plain(markdown: str) -> str:
    """One paragraph without its marks, on one line."""
    text = _TAG.sub("", _LINK.sub(r"\1", markdown))
    for _ in range(2):  # **bold with _italics_ in it**
        text = _MARKS.sub(lambda m: m[2] or m[4], text)
    return " ".join(text.replace("`", "").split()).lstrip("#> ")


def spoken(decision: VoiceDecision) -> str | None:
    """What of a decision is said aloud: an answer, a question, what was drawn and what went wrong. A view that changes is
    seen; and "Did you say ...?" stays on the screen, for it is what noise in the room leads to."""
    if decision.control == "speak_on" and not decision.low_confidence:
        return aloud(decision.say or "")  # so that it is heard to work
    if decision.look or decision.kind in ("control", "dictate") or decision.low_confidence:
        return None  # an answer that needs a picture comes with the picture
    if decision.kind == "chat":
        return aloud(decision.say) if decision.say else WAIT
    if not decision.say:
        return None
    drew = any(a.get("type") == "network_changed" for a in decision.actions)
    asks = bool(decision.question) and str(decision.question) in decision.say
    tells = decision.is_answer or decision.failed or decision.kind == "none"
    return aloud(decision.say) if drew or asks or tells else None
