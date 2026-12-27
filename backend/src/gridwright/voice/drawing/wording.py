"""The model's calls against the words that were said (docs/voice-agent.md section 8).

A model that has heard every word still sends a call now and then that the words contradict: a place nobody named, one call
for each of "two lines", "open the breaker" as closed. :func:`as_said` puts right what the words leave no doubt about, before
anything is looked up. The words are English ones; where none of them was said, the calls stay as they are.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from gridwright.llm.gateway import ToolCall
from gridwright.voice.drawing.amounts import UNIT_WORDS
from gridwright.voice.selectors import KINDS, Target, called, parse_target

_COUNTS = {2: "two|both|pair|couple", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight"}
# Words that say where. Without any of them ("then two transformers") drawing goes on from the last step.
_PLACE_SAID = re.compile(
    r"\b(?:at|on|onto|to|from|after|before|behind|below|under|beneath|above|over|near|by|beside|next|between|along|for|off|"
    r"with|there|here|it|this|that|these|those|them|each|every|both|all|end|start|same|its)\b",
    re.I,
)
# A size is no place: "two transformers of 75 kVA each", "with a rating of 75".
_SIZE_SAID = re.compile(
    rf"(?:\b(?:of|with)\s+(?:[\w.-]+\s+){{0,5}}?)?(?<![a-z])(?:{UNIT_WORDS})\b(?:\s+(?:each|both|all)\b)?"
    r"|\bwith\s+(?:an?\s+)?(?:rating|size|capacity|length)\b",
    re.I,
)
# A kind as it is named: "the last line", "both new transformers". Not in "the load break switch" or "the line breaker".
_ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1, "latest": -1, "newest": -1,
}  # fmt: skip
_NAMED = re.compile(
    r"\b(?:the|this|that|these|those|both|all|every|each|our|my)\s+(?P<how>(?:(?:of|the|very|new|other|same|selected|"
    rf"vertical|horizontal|overhead|distribution|two|three|four|five|six|\d+|{'|'.join(_ORDINALS)})\s+)*)"
    rf"(?:{'|'.join(f'(?P<{kind}>{called(kind)})' for kind in KINDS)})(?P<many>e?s)?\b"
    rf"(?![\s-]+(?:break|flow|{'|'.join(called(kind) for kind in KINDS)})\b)",
    re.I,
)
_POINTS = re.compile(
    r"\b(?:it|its|ones?|them|they|their|here|there|this|that|these|those|both|selected|selection|highlighted)\b",
    re.I,
)
_PLACE_OF = re.compile(
    r"\b(?:at|on|onto|to|from|after|before|behind|below|under|near|beside|along|of|off|with)\s+$", re.I
)
# "Open" and "close" as something to do, not as what something is ("the open breaker", "it's open").
_IS_SO = ("the", "an", "any", "all", "every", "this", "that", "is", "are", "was", "still", "already")
_TO_DO = "".join(rf"(?<!\b{word} )" for word in _IS_SO) + "(?<!'s )"
_TURN = r"\b(?:switch|turn|put)(?:ed|ing)?\s+(?:[\w-]+\s+){0,4}?"
_VERBS = {
    "open": re.compile(rf"{_TO_DO}\bopen\b|{_TURN}off\b|\btrip\b", re.I),
    "closed": re.compile(
        rf"{_TO_DO}\bclose\b(?!\s+(?:to|by)\b)|\b(?:switch|turn)(?:ed|ing)?\s+(?:back\s+)?on\b"
        rf"|{_TURN}on\b(?=\s*(?:$|[,.;!?]|(?:and|then|again|now|please)\b))",  # not "switch the breaker on S3"
        re.I,
    ),
}
# With one of these, or with a word for the other state, it takes more than a verb to say what is wanted.
_NOT_SO = re.compile(r"\b(?:not|never|no longer|instead|from)\b|n't\b", re.I)
_OTHER_STATE = {"open": re.compile(r"\b(?:clos|shut)", re.I), "closed": re.compile(r"\bopen", re.I)}
# "Close the open switch": which one it is, not another thing to do.
_WHICH_STATE = re.compile(
    rf"\b(?:the|that|this|all|every|both|any|an?)\s+(?:open|closed)\s+"
    rf"(?=(?:{called('breaker')}|{called('isolator')}|switch|fuse|recloser|{called('sectionalizer')}|one)(?:e?s)?\b)",
    re.I,
)
_REMOVES = re.compile(
    r"\b(?:remov\w*|delet\w*|eras\w*|drop|scrap|discard|ditch|dismantle|eliminate|clear|cut|lose|rid|undo|"
    r"(?:take|taking|throw|pull)\b.*\b(?:away|out|off|down))\b",
    re.I,
)
# Tools "open" and "close" may be about as well: with one of them in the reply the verb says nothing about a breaker.
_ALSO_OPEN = frozenset({"open_panel", "close_panel", "show_feeder", "set_view", "show_properties"})
# The verbs a step begins with; "select" is none, what follows it selects as well. A clause after "then" is always a step.
_DO = re.compile(
    "add|draw|put|place|insert|install|attach|hang|hook|build|run|connect|join|tie|link|remove|delete|erase|drop|change|set|"
    "swap|replace|raise|lower|increase|reduce|extend|open|close|show|hide|go|switch|turn|zoom|centre|center|highlight|"
    "colour|color|undo|redo|clear|fit|display|trip|get|bring|pull|move|rename|unselect|deselect|read|scan|import"
)
_LEADS_IN = re.compile(
    "and|then|also|now|please|just|next|first|finally|so|ok|okay|you|can|could|would|will|i|i'd|we|want|need|like|to|let's|"
    "let|me|us|after|that"
)
_TOKEN = re.compile(r"[a-z0-9]+(?:['.-][a-z0-9]+)*|[,;:.!?]", re.I)
# One of these answers a whole sentence, however many steps it has, or comes before the steps ("find").
_FOR_ALL = frozenset({"plan_network", "ask_user", "answer", "nothing", "find", "look", "read_sketch"})


def as_said(calls: Sequence[ToolCall], heard: str) -> list[ToolCall]:
    """The calls of one reply, put right where ``heard`` contradicts them."""
    if not heard:
        return list(calls)
    heard = heard.replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")
    calls = _verb_said(calls, heard)
    calls = [_kind_said(_where_said(c, heard), heard) for c in calls]
    return _counted(_after_busbar(calls, heard), heard)


def lacks_a_step(calls: Sequence[ToolCall], heard: str) -> bool:
    """Whether the sentence has more steps than the reply has calls: "open the schematic and draw a busbar" answered with
    the schematic alone."""
    if not calls or any(c.name in _FOR_ALL for c in calls):
        return False
    return len(as_said(calls, heard)) < steps_said(heard)


def steps_said(heard: str) -> int:
    """How many things a sentence asks for, as far as its verbs and "then" tell."""
    n, begins, then = 0, True, False
    for word in _TOKEN.findall(heard.lower().replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")):
        if word in ("and", "then") or not word[0].isalnum():
            begins, then = True, then or word == "then"
        elif begins and not _LEADS_IN.fullmatch(word):
            n += then or _DO.fullmatch(word) is not None
            begins = then = False
    return n


def _verb_said(calls: Sequence[ToolCall], heard: str) -> list[ToolCall]:
    """ "Open the breaker" opens it: it does not close it, and "close the fuse" does not remove it."""
    heard = _WHICH_STATE.sub("the ", heard)
    said = [s for s, verb in _VERBS.items() if verb.search(heard) and not _OTHER_STATE[s].search(heard)]
    if len(said) != 1 or _NOT_SO.search(heard) or any(c.name in _ALSO_OPEN for c in calls):
        return list(calls)
    state = said[0]

    def put_right(call: ToolCall) -> ToolCall:
        if call.name == "set_state":
            return replace(call, arguments={**call.arguments, "state": state})
        if call.name == "remove" and len(calls) == 1 and not _REMOVES.search(heard):
            return replace(call, name="set_state", arguments={**call.arguments, "state": state})
        return call

    return [put_right(c) for c in calls]


def _where_said(call: ToolCall, heard: str) -> ToolCall:
    """An ``add`` without its place when nobody said one: no word for it, and neither the element nor its kind."""
    at = _place(call)
    if at is None or at.ref or _PLACE_SAID.search(_SIZE_SAID.sub(" ", heard)):
        return call
    kind = at.kind if at.kind != call.arguments.get("kind") else None
    if any(_times_named(name, heard) for name in (at.id, at.label, kind) if name):
        return call
    return _without_place(call)


def _kind_said(call: ToolCall, heard: str) -> ToolCall:
    """The kind that was named goes into a target without one: "remove the last line" came as the last of anything, which was
    a transformer. An "it" or a "one" needs no kind, and where two kinds were named the words do not say which."""
    named = list(_NAMED.finditer(heard))
    args = dict(call.arguments) if isinstance(call.arguments, dict) else {}
    for key in ("target", "at", "from", "to"):
        target = parse_target(args.get(key))
        if target is None or target.described or target.ref:
            continue
        said = [m for m in named if key != "at" or _PLACE_OF.search(heard[: m.start()])]
        if target.ordinal is not None:
            said = [m for m in said if _ordinal(m) == target.ordinal]
        elif _POINTS.search(_NAMED.sub(" ", heard)):
            continue
        if call.name == "change":  # "set the load to 50 kVA" is about what the selected transformer carries
            said = [m for m in said if m["how"] or not m["load"]]
        kinds = {kind for kind in KINDS if any(m[kind] for m in said)}
        if len(kinds) != 1:
            continue
        ordinal = target.ordinal or (_ordinal(said[0]) if len(said) == 1 else None)
        which = target.which if ordinal is None else None
        full = {"kind": kinds.pop(), "ordinal": ordinal, "all": target.all, "which": which}
        args[key] = {k: v for k, v in full.items() if v}
        call = replace(call, arguments=args)
    return call


def _ordinal(named: re.Match[str]) -> int | None:
    """Which one "the last line" is; none for "the last two lines"."""
    places = [_ORDINALS[word] for word in named["how"].lower().split() if word in _ORDINALS]
    return places[0] if len(places) == 1 and not named["many"] else None


def _after_busbar(calls: Sequence[ToolCall], heard: str) -> list[ToolCall]:
    """ "At S3 a busbar with three lines": S3 was said once, for the busbar. The lines go on from the busbar, not from S3."""
    out: list[ToolCall] = []
    busbar: Target | str | None = None  # the place of the busbar drawn before
    for call in calls:
        at = _place(call)
        name = (at.id or at.label or at.kind) if at is not None and at.which is None and not at.ref else None
        place = _plain(at.id or at.label or "") or at if at is not None and name else None
        if call.name == "add" and call.arguments.get("kind") == "busbar":
            busbar = place
        elif name and place == busbar and _times_named(name, heard) <= 1:
            call = _without_place(call)
        out.append(call)
    return out


def _counted(calls: Sequence[ToolCall], heard: str) -> list[ToolCall]:
    """ "Add two lines" sent as two equal calls is one call for two lines (from one place, not one behind the other), and
    so are two calls for two lines each."""
    out: list[ToolCall] = []
    i = 0
    while i < len(calls):
        call = calls[i]
        n = 1
        if call.name == "add":
            while i + n < len(calls) and _same(calls[i + n], call):
                n += 1
        each = call.arguments.get("count", 1)
        if n > 1 and each == 1 and _times(n, heard):
            out.append(replace(call, arguments={**call.arguments, "count": n}))
        elif n > 1 and each != 1 and _times(each, heard) == 1:
            out.append(call)
        else:
            out.extend(calls[i : i + n])
        i += n
    return out


def _place(call: ToolCall) -> Target | None:
    at = call.arguments.get("at") if call.name == "add" else None
    return parse_target(at) if at else None


def _without_place(call: ToolCall) -> ToolCall:
    return replace(call, arguments={k: v for k, v in call.arguments.items() if k != "at"})


def _same(a: ToolCall, b: ToolCall) -> bool:
    return (a.name, a.arguments) == (b.name, b.arguments)


def _times(n: Any, heard: str) -> int:
    """How often a number was said."""
    return len(re.findall(rf"\b(?:{_COUNTS.get(n, n)}|{n})\b", heard, re.I))


def _times_named(name: str, heard: str) -> int:
    """How often an element was named, however it is written ("TR 7" for TR-7)."""
    return _plain(heard).count(_plain(name)) if _plain(name) else 0


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())
