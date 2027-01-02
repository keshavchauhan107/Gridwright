"""What the app says aloud (gridwright.voice.aloud), and its own voice in the microphone (gridwright.voice.echo)."""

from __future__ import annotations

from typing import Any

import pytest

from gridwright.voice.aloud import WAIT, aloud, gist, spoken
from gridwright.voice.echo import OwnVoice, without_echo
from gridwright.voice.models import VoiceDecision

LINES = {
    "Added TR-2, 250 kVA, at S3 (the feeder's usual size)": "Added T R 2, 250 k V A, at S 3, the feeder's usual size.",
    "Added load LD2, 75 kVA, at line S5 · Added BUS 1 at load LD2": (
        "Added load L D 2, 75 k V A, at line S 5. Added bus 1 at load L D 2."
    ),
    "S7 is the longest line, 840 m": "S 7 is the longest line, 840 metres.",
    "Change TR-7 from 630 kVA to 1,000 kVA?": "Change T R 7 from 630 k V A to 1000 k V A?",
    "Open breaker BRK-1 (1 load loses supply)?": "Open breaker B R K 1, 1 load loses supply?",
    "Connect line S3 to RIVERSIDE with 586 m of line (this closes a loop)?": (
        "Connect line S 3 to Riverside with 586 metres of line, this closes a loop?"
    ),
    "The feeder is 13.8 kV, with 12 transformers (3,150 kVA) and 4.2 km of line": (
        "The feeder is 13.8 k V, with 12 transformers, 3150 k V A and 4.2 kilometres of line."
    ),
    "Added a 50 A fuse FU-3 before TR-2": "Added a 50 amp fuse F U 3 before T R 2.",
    "50 A at the breaker, 1 A at the end": "50 amps at the breaker, 1 amp at the end.",
    "Total load: 420 kW and 180 kvar at 0.95 pu": "Total load: 420 kilowatts and 180 kilovars at 0.95 per unit.",
    "Conductor AAAC 100 mm², 1 km": "Conductor triple A C 100 square millimetres, 1 kilometre.",
    "Conductor ACSR 4/0": "Conductor A C S R 4 ought.",
    "PV system PV-1, 50 kW, 0.4 kV": "P V system P V 1, 50 kilowatts, 0.4 k V.",
    "The voltage drop at the far end is 4.7 %": "The voltage drop at the far end is 4.7 percent.",
    "0.95-1.05 p.u. on the 13.8/0.22 kV side": "0.95 to 1.05 per unit on the 13.8 and 0.22 k V side.",
    "Changed on 2026-12-27": "Changed on 2026-12-27.",
    "Load growth of 20 percent on FEEDER ONE": "Load growth of 20 percent on Feeder One.",
    "Opening ASHBROOK 8261": "Opening Ashbrook 8261.",
    "Transformer TR-104523, fed by N12A": "Transformer T R 1 0 4 5 2 3, fed by N 12 A.",
    "How many kVA is the load?": "How many k V A is the load?",
    "Rating 630 → 1000 kVA": "Rating 630 to 1000 k V A.",
    "Zoom level 15.5.": "Zoom level 15.5.",
    "I can't look at the screen right now": "I can't look at the screen right now.",
    "OK": "Okay.",
    "": "",
}


@pytest.mark.parametrize("shown", LINES)
def test_a_line_is_written_for_the_ear(shown: str) -> None:
    assert aloud(shown) == LINES[shown]
    assert aloud(LINES[shown]) == LINES[shown]  # what is written for the ear stays as it is


@pytest.mark.parametrize(
    ("markdown", "heard"),
    [
        (
            "**Load flow finished** for FEEDER ONE. The lowest voltage is **0.94 pu** at `N12`.\n\n"
            "| Line | Loading |\n|---|---|\n| S7 | 87 % |\n| S3 | 40 % |\n\nI suggest a larger conductor.",
            "Load flow finished for Feeder One. The lowest voltage is 0.94 per unit at N 12. The details are in the chat.",
        ),
        (
            "Here is the plan:\n\n1. Add a 250 kVA transformer at S3.\n2. Extend S7 by 300 m.\n\nShall I draw it?",
            "Here is the plan. The details are in the chat. Shall I draw it?",
        ),
        ("## Result\n\nNo violations found.", "No violations found."),
        ("- 12 transformers\n- 2 open switches", "12 transformers. 2 open switches."),
        ("Done.\n\n```json\n{}\n```\n", "Done."),
        (
            "I found two feeders. One is in ASHBROOK. The other is in HILLTOP, and they differ in voltage. Which one?",
            "I found two feeders. One is in Ashbrook. Which one?",
        ),
        (
            "See [the report](https://example.org/a_b.pdf) for the _details_.",
            "See the report for the details.",
        ),
        ("The peak is 4.2 MW. It is reached at 19:00.", "The peak is 4.2 megawatts. It is reached at 19:00."),
        ("", ""),
        ("| a | b |\n|---|---|\n| 1 | 2 |", ""),
    ],
)
def test_the_gist_of_a_chat_answer(markdown: str, heard: str) -> None:
    assert gist(markdown) == heard


def test_the_gist_is_short() -> None:
    assert len(gist("The feeder has twelve transformers, and all of them are well loaded. " * 30)) < 200
    assert gist("One sentence that never ends, " * 60).endswith(".")


@pytest.mark.parametrize(
    ("decision", "said"),
    [
        ({"kind": "none", "tier": 4, "say": "There are 4 loads", "is_answer": True}, "There are 4 loads."),
        ({"kind": "none", "tier": 4, "say": "Okay, left as it is"}, "Okay, left as it is."),
        (
            {
                "kind": "ui",
                "say": "Added TR-2",
                "actions": [{"type": "network_changed", "feeder": "F1", "ids": []}],
            },
            "Added T R 2.",
        ),
        (
            {
                "kind": "ui",
                "say": "Zoomed to TR-7 · Remove TR-7?",
                "ask": "confirm",
                "question": "Remove TR-7?",
                "actions": [{"type": "zoom_to_element", "id": "transformer:TR-7"}],
            },
            "Zoomed to T R 7. Remove T R 7?",
        ),
        ({"kind": "ui", "say": "Could not store it", "failed": True}, "Could not store it."),
        ({"kind": "chat", "chat_text": "Plan a feeder"}, WAIT),
        (
            {"kind": "chat", "chat_text": "x", "say": "Running a load flow on FEEDER ONE"},
            "Running a load flow on Feeder One.",
        ),
        # seen, not told
        ({"kind": "ui", "say": "Zoomed in", "actions": [{"type": "zoom", "step": "in"}]}, None),
        # a question that is still open is not asked again with every step in between
        ({"kind": "ui", "say": "Zoomed in", "ask": "confirm", "question": "Remove TR-7?"}, None),
        ({"kind": "none", "say": 'Did you say "yes"?', "low_confidence": True}, None),
        ({"kind": "none", "say": "Let me see", "look": "look-1"}, None),
        ({"kind": "control", "control": "confirm", "say": "Confirmed"}, None),
        ({"kind": "dictate", "say": "x"}, None),
        ({"kind": "none"}, None),
    ],
)
def test_what_of_a_decision_is_said(decision: dict[str, Any], said: str | None) -> None:
    assert spoken(VoiceDecision(**decision)) == said


# ------------------------------------------------------------------------------------------------ the app's own voice
ANSWER = "S 7 is the longest line, 840 metres."


@pytest.mark.parametrize(
    "heard",
    [
        "S7 is the longest line, 840 metres.",
        "S7 is the longest line, 840 meters",
        "is the longest line",
        "s seven is the longest line 840 m",
        "The longest lime, 840 metres",  # misheard in part
        "840 metres.",
        "line",
    ],
)
def test_the_apps_own_words_are_not_the_users(heard: str) -> None:
    assert without_echo(heard, ANSWER) == ""


@pytest.mark.parametrize(
    "heard",
    [
        "zoom in",
        "no",
        "stop",
        "What about S3?",
        "Make it the shortest line instead",
        "840",
        "yes",
        "is it overloaded",
    ],
)
def test_the_users_words_stay(heard: str) -> None:
    said = "There is now one question for you." if heard in ("no", "yes") else ANSWER
    kept = without_echo(heard, said)
    assert kept == ("" if heard == "840" else heard)  # a word of the answer, said at that very moment


def test_words_after_the_apps_are_the_users() -> None:
    assert without_echo("is the longest line, zoom to it", ANSWER) == "zoom to it"
    assert without_echo("the line zoom in", ANSWER) == "the line zoom in"  # too few to be sure
    assert without_echo("is the longest line", ANSWER, all_of_it=False) == "line"


def voice(text: str = "Which one: T R 7 near Station Road, or T R 9?") -> OwnVoice:
    own = OwnVoice()
    own.starts(text, 10_000)
    return own


def test_what_was_said_when_the_app_was_silent_is_never_an_echo() -> None:
    own = voice(ANSWER)
    own.stops(14_000)
    assert own.without("the longest line", 14_600, 16_000) == "the longest line"  # it began after the voice
    assert own.without("the longest line", 8_000, 11_000) == "the longest line"  # and this one before
    assert own.without("the longest line", 11_000, 12_500) == ""
    assert not own.over(8_000, 9_000)
    assert own.over(13_000, 15_000)
    assert own.without("the longest line", None, None) == "the longest line"


def test_an_answer_that_repeats_a_word_of_the_question_counts() -> None:
    """ "Which one: TR-7 near Station Road, or TR-9?" - "TR-7", said while the app is at the station."""
    own = voice()
    assert own.without("TR-7", 13_600, 14_800) == "TR-7"
    assert own.without("TR 7", 10_700, 12_000) == ""  # as the voice said it: its echo


def test_a_microphone_that_is_behind_does_not_hide_an_echo() -> None:
    """A busy computer lost four of ten seconds of audio, and what was read by then has been stopped since."""
    own = OwnVoice()
    text = (
        "Line S 3 is the shortest line of this feeder. It leads from the first pole to the last one in the east, "
        "and nothing is connected behind it so far."
    )
    own.starts(text, 113_500)
    own.stops(119_800)
    misheard = "first pull to the last way in the east, and nothing is connected behind it."
    assert own.without(misheard, 116_768, 119_712) == ""


def test_who_goes_on_after_the_voice_has_stopped_is_the_user() -> None:
    own = voice()
    own.stops(12_000)  # the browser stops it when someone talks
    assert own.without("TR-7", 11_200, 13_000) == "TR-7"
    assert own.without("TR-7", 11_200, 12_400) == ""


def test_after_an_interruption_the_voice_goes_on_where_it_was() -> None:
    own = voice()
    own.stops(12_000)
    own.starts("Which one: T R 7 near Station Road, or T R 9?", 14_000, played_ms=2_000)
    assert own.speaking
    assert own.without("near station road", 13_900, 15_400) == ""
    assert own.without("which one", 15_500, 16_500) == "which one"  # that was long ago
