"""The Tier 1 voice router: normalisation, slot resolvers, fallbacks to the chat, and speed."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from gridwright.domain.hierarchy import Hierarchy
from gridwright.voice.catalogue import CATALOGUE_FILE, builtin_catalogue, parse_catalogue
from gridwright.voice.context import ScreenContext
from gridwright.voice.router import VoiceRouter
from gridwright.voice.slots import (
    STUDY_TYPES,
    FeederIndex,
    FeederName,
    SlotEnv,
    parse_number,
    resolve_overlay,
)

FEEDERS = [
    FeederName("ASHB_11KV_008261", "ASHBROOK 8261"),
    FeederName("ASHB_11KV_008262", "ASHBROOK 8262"),
    FeederName("RVSD-11KV-000001", "FEEDER ONE", ("RVSD-11KV-000001 - FEEDER ONE",)),
    FeederName("HLTW_11KV_000310", "HILLTOP 310"),
]
# Feeders of the live test's workspace (2026-12-20): three share ASHB / ASHBOURNE, two share 2LK1-11KV / VIHAR.
REAL_FEEDERS = [
    FeederName("2LK1-11KV-081869", "NORTHFIELD VIA LAKESIDE"),
    FeederName("2LK1-11KV-081899", "RIVERBEND WTP-I"),
    FeederName("ASHB-11KV-008261", "ASHBOURNE FDR-II"),
    FeederName("ASHB-11KV-008268", "ASHBOURNE FDR FDR-I"),
    FeederName("MAPL-11KV-027403", "ASHBOURNE -1"),
]
SCREEN: dict[str, Any] = {
    "view": "geo",
    "active_feeder": "RVSD-11KV-000001",
    "active_feeder_name": "FEEDER ONE",
}


@pytest.fixture
def router() -> VoiceRouter:
    return VoiceRouter(builtin_catalogue(), FeederIndex.build(FEEDERS))


class TestNormalisation:
    def test_fillers_punctuation_and_case(self, router: VoiceRouter) -> None:
        d = router.route("Okay, can you please switch to the Schematic now?", SCREEN)
        assert d.normalised == "switch to the schematic"
        assert d.command_id == "view.schematic" and d.actions == [{"type": "set_view", "view": "schematic"}]
        assert d.text == "Okay, can you please switch to the Schematic now?"  # the transcript as heard
        assert router.route("Zoom in, please.", SCREEN).command_id == "zoom.in"
        assert router.route("Let's just open the layers then", SCREEN).command_id == "panel.open"

    def test_corrections(self, router: VoiceRouter) -> None:
        assert router.route("run a load flaw", SCREEN).command_id == "study.load_flow"
        assert router.route("Switch to S.L.D.", SCREEN).command_id == "view.schematic"
        assert router.route("loadflow on this feeder", SCREEN).command_id == "study.load_flow"
        assert "busbar" in router.route("draw a bus bar below the breaker", SCREEN).normalised

    def test_noise_is_none(self, router: VoiceRouter) -> None:
        for heard in ("", "   ", "uh", "Um... uh", "...", "okay", "Thank you.", "hmm, ok"):
            d = router.route(heard, SCREEN)
            assert d.kind == "none" and d.command_id is None and not d.actions, heard

    def test_hesitations_inside_a_command(self, router: VoiceRouter) -> None:
        d = router.route("open the, um, layers", SCREEN)
        assert d.command_id == "panel.open" and d.slots == {"panel": "layers"}


class TestSlots:
    @pytest.mark.parametrize(
        "spoken",
        [
            "open feeder ASHB 8261",
            "open feeder ashb underscore 11 kv underscore 008261",
            "open feeder ASHB_11KV_008261",
            "open feeder ashbrook 8261",
            "open feeder eight two six one",
            "open feeder eighty two sixty one",
            "go to feeder 8261",
            "open feeder ashbrooke 8261",  # misheard: close enough, and clearly closer than 8262
        ],
    )
    def test_feeder_names(self, router: VoiceRouter, spoken: str) -> None:
        d = router.route(spoken, SCREEN)
        assert d.kind == "ui" and d.slots == {
            "feeder": "ASHB_11KV_008261",
            "feeder_name": "ASHBROOK 8261",
        }, d
        assert d.actions == [{"type": "focus_feeder", "feeder": "ASHB_11KV_008261"}]
        assert d.say == "Opening ASHBROOK 8261"  # the name, not the code

    def test_number_words_in_names(self, router: VoiceRouter) -> None:
        assert router.route("open feeder one", SCREEN).slots["feeder"] == "RVSD-11KV-000001"
        assert router.route("open hilltop", SCREEN).slots["feeder"] == "HLTW_11KV_000310"

    def test_ambiguous_or_unknown_feeder_goes_to_chat(self, router: VoiceRouter) -> None:
        for heard in ("open feeder ashbrook", "Open feeder Atlantis 9"):
            d = router.route(heard, SCREEN)
            assert d.kind == "chat" and d.chat_text == heard and not d.actions, d
            assert (
                d.tier == 3 and d.command_id is None and d.model is None
            )  # the agent asks; nothing is guessed

    def test_this_feeder_is_the_active_one(self, router: VoiceRouter) -> None:
        for heard in (
            "run a load flow",
            "run a load flow on this feeder",
            "validate it",
            "check the voltages",
        ):
            d = router.route(heard, SCREEN)
            assert d.kind == "chat" and d.slots["feeder"] == "RVSD-11KV-000001", heard
            assert d.chat_text and d.chat_text.endswith("feeder RVSD-11KV-000001")
            assert d.model == "builtin::planner"
        named = router.route("run a load flow on feeder ashb 8261", SCREEN)
        assert named.chat_text == "Run a load flow on feeder ASHB_11KV_008261"
        assert router.route("validate feeder one", SCREEN).slots["feeder"] == "RVSD-11KV-000001"

    def test_no_active_feeder_goes_to_chat(self, router: VoiceRouter) -> None:
        d = router.route("Run a load flow", {"view": "geo"})
        assert d.kind == "chat" and d.tier == 3 and d.command_id is None
        assert d.chat_text == "Run a load flow" and d.model is None and d.slots == {}

    @pytest.mark.parametrize(
        ("words", "value"),
        [
            ("20", 20), ("20 percent", 20), ("20%", 20), ("twenty", 20), ("twenty five", 25), ("twenty-five", 25),
            ("one hundred and five", 105), ("a hundred", 100), ("two point five", 2.5), ("2.5", 2.5),
            ("fifteen percent", 15), ("two thousand", 2000), ("zero", 0), ("banana", None), ("", None),
        ],
    )  # fmt: skip
    def test_numbers(self, words: str, value: float | None) -> None:
        assert parse_number(words) == value

    def test_word_numbers_in_commands(self, router: VoiceRouter) -> None:
        d = router.route("What if the load grows by twenty five percent?", SCREEN)
        assert d.command_id == "study.what_if_load" and d.slots["percent"] == 25
        assert d.chat_text == "What if the load grows by 25% on feeder RVSD-11KV-000001"
        z = router.route("zoom to level fourteen", SCREEN)
        assert z.actions == [{"type": "zoom", "zoom": 14}]  # a whole "{level}" keeps the number type

    def test_overlay_names(self) -> None:
        env = SlotEnv(ScreenContext(overlay={"study_id": "st_9", "name": "hosting_kw"}), FeederIndex())
        assert resolve_overlay("the voltages", env) == "voltage"
        assert resolve_overlay("hosting capacity", env) == "hosting_kw"
        assert resolve_overlay("fault level", env) == "fault_current"
        assert resolve_overlay("it", env) == "hosting_kw"  # the overlay on screen
        assert resolve_overlay("arc flash", env) == "arc_flash"
        assert resolve_overlay("bananas", env) is None

    def test_overlay_needs_a_study(self, router: VoiceRouter) -> None:
        shown = router.route("show the loading overlay", {**SCREEN, "last_study_id": "st_7"})
        assert shown.actions == [{"type": "show_overlay", "study_id": "st_7", "overlay": "loading"}]
        no_study = router.route("show the loading overlay", SCREEN)
        assert no_study.kind == "chat" and no_study.chat_text == "show the loading overlay"

    def test_views_and_panels(self, router: VoiceRouter) -> None:
        d = router.route("show feeder ashb 8261 as a single line diagram", SCREEN)
        assert d.actions == [{"type": "focus_feeder", "feeder": "ASHB_11KV_008261", "view": "schematic"}]
        assert router.route("open the issues", SCREEN).slots == {"panel": "findings"}
        assert router.route("hide the sidebar", SCREEN).actions == [
            {"type": "close_panel", "panel": "drawer"}
        ]
        assert router.route("close all panels", SCREEN).actions == [{"type": "close_panel", "panel": "all"}]


class TestStrictFeeders:
    """F5: a feeder resolves only with a clear, fully covered winner; anything else goes to the chat."""

    @pytest.fixture
    def real(self) -> VoiceRouter:
        return VoiceRouter(builtin_catalogue(), FeederIndex.build(REAL_FEEDERS))

    @pytest.mark.parametrize(
        "heard",
        [
            "Open feeder ASHB 1.",  # the live test's mishearing of "ashbrook": no feeder has both ASHB and 1
            "Open feeder ASHB one.",
            "open feeder ashbrook",  # no such feeder
            "Open feeder ASHB.",  # two feeders have the code word ASHB
            "open feeder ashbourne",  # three feeders have that name word
            "open feeder 2LK1 11KV",  # two feeders
            "open feeder vihar",
        ],
    )
    def test_unresolved_goes_to_chat(self, real: VoiceRouter, heard: str) -> None:
        d = real.route(heard, {"view": "geo", "active_feeder": "2LK1-11KV-081869"})
        assert (d.kind, d.tier, d.command_id, d.chat_text, d.actions) == ("chat", 3, None, heard, []), d

    @pytest.mark.parametrize(
        ("heard", "code"),
        [
            ("Open feeder RIVERBEND WTP I.", "2LK1-11KV-081899"),
            ("Open feeder 2LK1 11KV 081899.", "2LK1-11KV-081899"),
            ("open feeder riverband", "2LK1-11KV-081899"),  # misheard word, still clearly this one
            ("open feeder northfield", "2LK1-11KV-081869"),
            ("Open feeder ASHB 8261.", "ASHB-11KV-008261"),
            ("open feeder 27403", "MAPL-11KV-027403"),
            ("open feeder MAPL", "MAPL-11KV-027403"),
        ],
    )
    def test_resolved(self, real: VoiceRouter, heard: str, code: str) -> None:
        d = real.route(heard, {"view": "geo"})
        assert d.kind == "ui" and d.actions == [{"type": "focus_feeder", "feeder": code}], d
        assert d.slots["feeder_name"] == next(f.name for f in REAL_FEEDERS if f.code == code)
        assert d.say == f"Opening {d.slots['feeder_name']}"

    def test_the_runner_up_must_be_clearly_behind(self) -> None:
        index = FeederIndex.build([FeederName("A1", "PINE HILL"), FeederName("A2", "PINE HILLS")])
        assert index.match("shiv nagr") is None  # 0.94 against 0.89: too close to call
        assert index.match("pine hill") == "A1"  # said exactly
        assert index.match("pine hills") == "A2"

    def test_a_name_said_exactly_resolves(self) -> None:
        """Names of the live workspace: the exact name wins even where a near twin scores close to it."""
        index = FeederIndex.build(
            [
                FeederName("HLTP-11KV-027861", "A-BLOCK BIRCHWOOD"),
                FeederName("HLTP-11KV-009021", "C-BLOCK BIRCHWOOD"),
                FeederName("ASHB-11KV-008267", "STONEBRIDGE"),
                FeederName("MAPL-11KV-008796", "STONEBRIDGE"),
            ]
        )
        assert index.match("a block birchwood") == "HLTP-11KV-027861"  # "a" is part of this name
        assert index.match("c block birchwood") == "HLTP-11KV-009021"
        assert index.match("block birchwood") is None  # 1.0 against 0.94: too close
        assert index.match("stonebridge") is None  # two feeders have that name

    def test_every_spoken_word_must_match(self) -> None:
        index = FeederIndex.build([FeederName("X-11KV-000310", "HILLTOP 310")])
        assert index.match("hilltop 310") == "X-11KV-000310"
        assert index.match("hilltop 311") is None  # numbers must be equal
        assert index.match("hilltop bazaar") is None  # an extra word that is not in the feeder's name
        assert index.match("kar") is None  # a prefix is not a match any more
        assert index.name_of("X-11KV-000310") == "HILLTOP 310" and index.name_of("nope") is None


class TestSayAndZoom:
    def test_say_uses_display_names(self, router: VoiceRouter) -> None:
        """F6: the feeder's name, the panel and overlay names as the UI shows them; actions keep the ids."""
        toolbar = router.route("show the map toolbar", SCREEN)
        assert toolbar.say == "Opened toolbar"
        assert toolbar.actions == [{"type": "open_panel", "panel": "map_toolbar"}]
        assert router.route("close the toolbar", SCREEN).say == "Closed toolbar"
        for said in (
            "Open tools.",
            "Open tool.",
            "Show me the tools",
            "Open the tools tab",
            "Open the toolbox",
        ):
            assert router.route(said, {**SCREEN, "view": "schematic"}).actions == toolbar.actions
        for heard in (
            "Close to als.",
            "Close to all bar.",
            "Close dual bar.",
            "High tools.",
        ):  # as Whisper writes it
            assert router.route(heard, SCREEN).say == "Closed toolbar"
        assert router.route("open the layers", SCREEN).say == "Opened layers"
        hosting = router.route("show hosting capacity", {**SCREEN, "last_study_id": "st_1"})
        assert hosting.say == "Showing hosting capacity"
        assert hosting.actions == [{"type": "show_overlay", "study_id": "st_1", "overlay": "hosting_kw"}]
        assert (
            router.route("show the voltage overlay", {**SCREEN, "last_study_id": "st_1"}).say
            == "Showing voltage"
        )
        load_flow = router.route("run a load flow", SCREEN)
        assert load_flow.say == "Running a load flow on FEEDER ONE"
        assert load_flow.chat_text == "Run a load flow on feeder RVSD-11KV-000001"  # the agent gets the code
        assert router.route("validate feeder ashb 8261", SCREEN).say == "Validating ASHBROOK 8261"
        what_if = router.route("what if load grows 20%", SCREEN)
        assert what_if.say == "Load growth of 20 percent on FEEDER ONE"
        shown = router.route("show feeder ashb 8261 on the map", SCREEN)
        assert shown.say == "Opening ASHBROOK 8261"

    @pytest.mark.parametrize(
        ("heard", "view", "command", "value", "say"),
        [
            ("zoom to level 15", "geo", "zoom.level", 15, "Zoom to level 15"),
            ("Zoom level twelve.", "geo", "zoom.level", 12, "Zoom to level 12"),
            ("set zoom to level 16", "geo", "zoom.level", 16, "Zoom to level 16"),
            ("zoom to 14", None, "zoom.level", 14, "Zoom to level 14"),  # no view given: the map
            ("Zoom to level 0.", "geo", "zoom.level", 0, "Zoom to level 0"),
            ("Zoom to 150 percent.", "schematic", "zoom.percent", 150, "Zoom to 150 percent"),
            ("zoom to 150%", "schematic", "zoom.percent", 150, "Zoom to 150 percent"),
            ("set the zoom to eighty per cent", "schematic", "zoom.percent", 80, "Zoom to 80 percent"),
            ("Zoom to a hundred and fifty percent.", "schematic", "zoom.percent", 150, "Zoom to 150 percent"),
        ],
    )
    def test_zoom_has_a_unit(
        self, router: VoiceRouter, heard: str, view: str | None, command: str, value: int, say: str
    ) -> None:
        """C2: a map level in the geo view, a percentage in the Schematic view (design 6.1)."""
        d = router.route(heard, {**SCREEN, "view": view})
        assert d.command_id == command and d.actions == [{"type": "zoom", "zoom": value}], d
        assert d.say == say

    @pytest.mark.parametrize(
        ("heard", "view"),
        [
            ("Zoom to 150 percent.", "geo"),  # a percentage on the map
            ("zoom to 80%", None),
            ("Zoom to level 15.", "schematic"),  # a map level in the schematic
            ("Zoom to fifteen.", "schematic"),
            ("Zoom to level 500.", "geo"),  # out of range
            ("Zoom to 0 percent.", "schematic"),
            ("Zoom to 900 percent.", "schematic"),
            ("Zoom to one fifty percent.", "schematic"),  # not one grammatical number (C3)
            ("Zoom to level twelve fifteen.", "geo"),
        ],
    )
    def test_zoom_in_the_other_unit_goes_to_chat(
        self, router: VoiceRouter, heard: str, view: str | None
    ) -> None:
        d = router.route(heard, {**SCREEN, "view": view})
        assert (d.kind, d.tier, d.chat_text, d.actions) == ("chat", 3, heard, []), d

    def test_zoom_to_a_feeder_is_not_a_level(self, router: VoiceRouter) -> None:
        assert router.route("zoom to feeder ashb 8261", SCREEN).command_id == "feeder.open"
        assert router.route("zoom to fit", SCREEN).command_id == "zoom.fit"


class TestConfidenceGate:
    """F1: an unreliable final keeps ui and dictate decisions; control and chat become "Did you say ...?"."""

    def test_control_and_chat_become_none(self, router: VoiceRouter) -> None:
        yes = router.route("Yes.", SCREEN, no_speech_prob=0.9, avg_logprob=-0.3)
        assert (yes.kind, yes.low_confidence, yes.say) == ("none", True, 'Did you say "Yes"?')
        assert yes.command_id == "control.confirm" and yes.control == "confirm"  # kept for a retry
        assert not yes.actions
        load_flow = router.route("run a load flow", SCREEN, avg_logprob=-1.4)
        assert load_flow.kind == "none" and load_flow.low_confidence and load_flow.tier == 1
        assert load_flow.command_id == "study.load_flow"
        assert load_flow.chat_text == "Run a load flow on feeder RVSD-11KV-000001"
        bye = router.route("Bye.", SCREEN, no_speech_prob=0.7, avg_logprob=-0.2)  # tier 3 too
        assert (bye.kind, bye.tier, bye.chat_text, bye.say) == ("none", 3, "Bye.", 'Did you say "Bye"?')
        assert router.route("new chat", SCREEN, no_speech_prob=0.61).kind == "none"

    def test_ui_noise_and_reliable_finals_stand(self, router: VoiceRouter) -> None:
        ui = router.route("switch to schematic", SCREEN, no_speech_prob=0.9, avg_logprob=-2.0)
        assert ui.kind == "ui" and not ui.low_confidence and ui.say == "Schematic view"
        noise = router.route("uh", SCREEN, no_speech_prob=0.9)
        assert noise.kind == "none" and not noise.low_confidence and noise.say is None
        for no_speech, logprob in ((0.6, -1.0), (None, None), (0.01, None), (None, -0.5)):  # limits included
            d = router.route("yes", SCREEN, no_speech_prob=no_speech, avg_logprob=logprob)
            assert d.kind == "control" and not d.low_confidence, (no_speech, logprob)

    def test_dictate_stands(self) -> None:
        data = yaml.safe_load(CATALOGUE_FILE.read_text(encoding="utf-8"))
        data["commands"].insert(0, {"id": "dictate.note", "kind": "dictate", "patterns": ["note {text}"],
                                    "slots": {"text": "text"}, "examples": ["note hello"]})  # fmt: skip
        router = VoiceRouter(parse_catalogue(data), FeederIndex())
        d = router.route("note the busbar is long", SCREEN, no_speech_prob=0.95)
        assert d.kind == "dictate" and not d.low_confidence

    def test_thresholds_are_settings(self) -> None:
        strict = VoiceRouter(builtin_catalogue(), FeederIndex(), no_speech_max=0.2, logprob_min=-0.5)
        assert strict.route("yes", SCREEN, no_speech_prob=0.3).kind == "none"
        assert strict.route("yes", SCREEN, avg_logprob=-0.6).kind == "none"
        assert strict.route("yes", SCREEN, no_speech_prob=0.1, avg_logprob=-0.4).kind == "control"


class TestDecisions:
    def test_unmatched_goes_to_chat_unchanged(self, router: VoiceRouter) -> None:
        heard = "Draw a horizontal busbar below the breaker"
        d = router.route(heard, SCREEN)
        assert (d.kind, d.tier, d.command_id, d.chat_text, d.model) == ("chat", 3, None, heard, None)

    def test_controls(self, router: VoiceRouter) -> None:
        cases = {
            "yes go ahead": "confirm", "No, don't.": "reject", "cancel that": "cancel", "stop listening": "stop",
            "start dictation": "dictate_on", "stop dictation": "dictate_off", "new chat": "new_chat",
            "What can I say?": "help",
        }  # fmt: skip
        for heard, control in cases.items():
            d = router.route(heard, SCREEN)
            assert d.kind == "control" and d.control == control, heard

    def test_screen_context_may_be_missing_or_invalid(self, router: VoiceRouter) -> None:
        assert router.route("zoom out", None).command_id == "zoom.out"
        assert router.route("zoom out", {"selection": "not a list"}).command_id == "zoom.out"
        assert router.route("validate it", None).kind == "chat"

    def test_decision_shape(self, router: VoiceRouter) -> None:
        body = router.route("switch to schematic", SCREEN).model_dump(mode="json")
        assert set(body) == {"kind", "command_id", "tier", "text", "normalised", "actions", "chat_text", "model",
                             "control", "say", "speak", "ask", "question", "failed", "slots", "low_confidence",
                             "applied", "is_answer", "look", "look_at"}  # fmt: skip
        assert body["low_confidence"] is False
        assert body["say"] == "Schematic view"


class TestReviewRound3:
    """The 2026-12-20 review of ~320 transcripts (C1-C11)."""

    @pytest.mark.parametrize("heard", ["Yes?", "Approve?", "No?", "Can you do it?", "Do it?", "Confirm?", "Reject?",
                                       "Sure?", "Go ahead?", "Proceed?", "Yes, but why?"])  # fmt: skip
    def test_a_question_is_not_an_approval(self, router: VoiceRouter, heard: str) -> None:
        """C1: a question never confirms or rejects; it goes to the chat."""
        d = router.route(heard, SCREEN)
        assert (d.kind, d.tier, d.control, d.chat_text) == ("chat", 3, None, heard), d

    @pytest.mark.parametrize(
        ("heard", "control"),
        [("Yes.", "confirm"), ("Yes", "confirm"), ("Confirm.", "confirm"), ("No.", "reject"), ("Yes!", "confirm"),
         ("What can I say?", "help"), ("Stop?", "cancel")],
    )  # fmt: skip
    def test_statements_still_control(self, router: VoiceRouter, heard: str, control: str) -> None:
        d = router.route(heard, SCREEN)
        assert d.kind == "control" and d.control == control, d

    @pytest.mark.parametrize(
        ("words", "value"),
        [
            ("one fifty", None), ("one five zero", None), ("twelve fifteen", None), ("fifteen five", None),
            ("twenty twenty", None), ("20 30", None), ("20, 30", None), ("twenty thirty", None), ("1 5", None),
            ("20 20", None), ("20 percent 30 percent", None), ("20 percent 30", None), ("two five", None),
            ("a fifty", None), ("hundred and", None), ("2,000", None),
            ("twenty five", 25), ("a hundred and fifty", 150), ("one hundred fifty", 150), ("15", 15),
            ("0.5", 0.5), ("point five", 0.5), ("zero point five", 0.5), ("two thousand five hundred", 2500),
            ("two thousand and twenty", 2020), ("fifteen hundred", 1500), ("a thousand", 1000),
            ("ninety nine percent", 99),
        ],
    )  # fmt: skip
    def test_numbers_must_be_grammatical(self, words: str, value: float | None) -> None:
        """C3: one digit token alone or a grammatical English number; anything else is unresolved."""
        assert parse_number(words) == value

    @pytest.mark.parametrize(
        "heard",
        ["What if load grows by 20, 30 percent?", "What if load grows by twenty, thirty percent?",
         "What if load grows by two five percent?", "What if the load grows by 20 percent 30 percent?"],
    )  # fmt: skip
    def test_two_numbers_go_to_chat(self, router: VoiceRouter, heard: str) -> None:
        d = router.route(heard, SCREEN)
        assert (d.kind, d.tier, d.chat_text) == ("chat", 3, heard), d

    def test_load_drop(self, router: VoiceRouter) -> None:
        """C5: a decrease is its own command; the planner reads its chat text as 1 - N/100."""
        for heard in (
            "What if load decreases by 10 percent?",
            "what if the load drops 10%",
            "Reduce the load by 10%.",
        ):
            d = router.route(heard, SCREEN)
            assert d.command_id == "study.what_if_load_drop", heard
            assert d.chat_text == "What if the load decreases by 10% on feeder RVSD-11KV-000001"
            assert d.say == "Load drop of 10 percent on FEEDER ONE" and d.model == "builtin::planner"
        tool, args = _planner_call(d.chat_text or "", "RVSD-11KV-000001")
        assert tool == "what_if" and args["scenario"]["edits"][0]["factor"] == 0.9
        assert args["feeder"] == "RVSD-11KV-000001"

    @pytest.mark.parametrize(
        ("heard", "study_type", "name"),
        [
            ("Run a hosting capacity study.", "hosting_capacity", "hosting capacity"),
            ("Run an N minus one study.", "contingency_n1", "N-1 contingency"),
            ("Run an N-1 study.", "contingency_n1", "N-1 contingency"),
            ("Run a contingency analysis.", "contingency_n1", "N-1 contingency"),
            ("Run a losses study.", "losses_energy", "energy losses"),
            ("Run an energy losses study.", "losses_energy", "energy losses"),
            ("Run a short circuit study.", "protection_adequacy", "protection adequacy"),
            ("Run a fault level study.", "protection_adequacy", "protection adequacy"),
            ("Run a protection study on Feeder One.", "protection_adequacy", "protection adequacy"),
            ("Run a protection coordination study.", "protection_coordination", "protection coordination"),
            ("Run a motor starting study.", "motor_starting", "motor starting"),
            ("Run a microgrid study.", "microgrid_island", "microgrid islanding"),
            ("Run an islanding study.", "microgrid_island", "microgrid islanding"),
            ("Run a DER impact study.", "der_impact", "DER impact"),
            ("Run a PV impact study.", "der_impact", "DER impact"),
            ("Run a battery siting study.", "bess_siting", "battery siting"),
            ("Run a BESS study.", "bess_siting", "battery siting"),
            ("Run a capacitor placement study.", "capacitor_placement", "capacitor placement"),
            ("Run a voltage regulation study.", "voltage_regulation", "voltage regulation"),
            ("Run an unbalance study.", "unbalance", "unbalance"),
            ("Run a harmonics study.", "harmonics", "harmonics"),
            ("Do a reliability analysis.", "reliability", "reliability"),
            ("Run an arc flash study.", "arc_flash", "arc flash"),
            ("Run a yearly energy study.", "yearly_energy", "yearly energy"),
            ("Run a load growth study.", "load_growth", "load growth"),
            ("Run hosting capacity on this feeder.", "hosting_capacity", "hosting capacity"),
        ],
    )
    def test_study_names_are_resolved(
        self, router: VoiceRouter, heard: str, study_type: str, name: str
    ) -> None:
        """C6: spoken names map to Gridwright Study ids; the chat text is fixed per type and the planner acts on it."""
        d = router.route(heard, SCREEN)
        assert d.command_id == "study.run" and d.slots["study"] == study_type, d
        assert d.say == f"Running the {name} study on FEEDER ONE"
        assert d.chat_text == f"Run {STUDY_TYPES[study_type].text} on feeder RVSD-11KV-000001"
        acts = study_type not in {"motor_starting", "microgrid_island", "der_impact"}
        assert d.model == ("builtin::planner" if acts else None)
        tool, args = _planner_call(d.chat_text or "", "RVSD-11KV-000001")
        if acts:
            assert (tool, args.get("study_type"), args.get("feeder")) == (
                "run_study",
                study_type,
                "RVSD-11KV-000001",
            ), (tool, args)
        else:
            assert tool != "run_study" or args.get("study_type") != study_type

    @pytest.mark.parametrize("heard", ["Run a banana study.", "Run a validation study.", "Do a quick study."])
    def test_unknown_study_names_go_to_chat(self, router: VoiceRouter, heard: str) -> None:
        d = router.route(heard, SCREEN)
        assert (d.kind, d.tier, d.chat_text) == ("chat", 3, heard), d

    @pytest.mark.parametrize(
        ("heard", "command"),
        [
            ("Back to the map.", "view.geo"), ("Go back to the geographic view.", "view.geo"), ("Map.", "view.geo"),
            ("Back to schematic.", "view.schematic"), ("Go back to the single line diagram.", "view.schematic"),
            ("Show the schematic for feeder ashbrook 8261.", "feeder.open_view"),
            ("Open the map view of feeder Hilltop 310.", "feeder.open_view"),
            ("Stop the load flow.", "control.cancel"), ("Cancel the study.", "control.cancel"),
            ("Stop listening.", "control.stop"), ("Stop the mic.", "control.stop"), ("Mute.", "control.stop"),
            ("Turn off voice control.", "control.stop"), ("Disable the microphone.", "control.stop"),
            ("Turn on dictation.", "control.dictate_on"), ("Switch off dictation mode.", "control.dictate_off"),
            ("Hide the voltages.", "overlay.clear_named"), ("Turn off the loading.", "overlay.clear_named"),
            ("Undo that change.", "edit.undo"), ("Undo my change.", "edit.undo"),
            ("Check the feeder.", "feeder.validate"), ("Check this network.", "feeder.validate"),
            ("Run a validation check.", "feeder.validate"),
            ("Zoom out a bit more.", "zoom.out"), ("Fit.", "zoom.fit"),
        ],
    )  # fmt: skip
    def test_common_phrasings(self, router: VoiceRouter, heard: str, command: str) -> None:
        """C7: phrasings the review heard that fell to the chat although the command exists."""
        d = router.route(heard, {**SCREEN, "overlay": {"study_id": "st_1", "name": "voltage"}})
        assert d.command_id == command, d

    @pytest.mark.parametrize(
        "heard",
        [
            "Remove the load.",
            "Turn off the load.",
            "Clear the fault.",
            "Remove the voltages.",
            "Hide the dip.",
        ],
    )
    def test_network_words_never_clear_an_overlay(self, router: VoiceRouter, heard: str) -> None:
        """'Remove the load' sounds like an edit: it goes to the chat, never to a silent overlay clear."""
        d = router.route(heard, {**SCREEN, "overlay": {"study_id": "st_1", "name": "loading"}})
        assert d.kind == "chat" and d.command_id is None, d

    def test_hide_it_needs_an_overlay_on_screen(self, router: VoiceRouter) -> None:
        on_screen = router.route("Hide it.", {**SCREEN, "overlay": {"study_id": "st_1", "name": "voltage"}})
        assert on_screen.actions == [{"type": "clear_overlay"}]
        assert router.route("Hide it.", SCREEN).kind == "chat"

    @pytest.mark.parametrize(
        ("heard", "code"),
        [
            ("Open feeder ashbourne fdr two.", "ASHB-11KV-008261"),
            ("Open feeder ashbourne fdr 2.", "ASHB-11KV-008261"),
            ("Open feeder Ashbourne FDR II.", "ASHB-11KV-008261"),
            ("Open feeder riverbend wtp one.", "2LK1-11KV-081899"),
            ("Open feeder riverbend wtp 1.", "2LK1-11KV-081899"),
            ("Open feeder ashbourne fdr fdr one.", "ASHB-11KV-008268"),
            ("Open feeder a s h b eleven k v zero zero eight two six one.", "ASHB-11KV-008261"),
            ("Open feeder two l k one eleven kv zero eight one eight nine nine.", "2LK1-11KV-081899"),
            ("Open feeder 2lk1 11kv 081899.", "2LK1-11KV-081899"),
        ],
    )
    def test_spoken_numbers_and_codes_in_names(self, heard: str, code: str) -> None:
        """C8: Roman numerals as digits or words, and codes spelled out with their zeros."""
        real = VoiceRouter(builtin_catalogue(), FeederIndex.build(REAL_FEEDERS))
        d = real.route(heard, {"view": "geo"})
        assert d.actions == [{"type": "focus_feeder", "feeder": code}], d

    def test_undo_names_its_feeder(self, router: VoiceRouter) -> None:
        """C9: undo acts on the feeder on screen; with none open the chat asks."""
        d = router.route("Undo.", SCREEN)
        assert d.chat_text == "Undo the last change on feeder RVSD-11KV-000001"
        assert d.say == "Undoing the last change on FEEDER ONE"
        assert _planner_call(d.chat_text or "", "RVSD-11KV-000001") == (
            "undo_last_change",
            {"feeder": "RVSD-11KV-000001"},
        )
        none = router.route("Undo.", {"view": "geo"})
        assert (none.kind, none.tier, none.chat_text) == ("chat", 3, "Undo.")

    def test_wording(self, router: VoiceRouter) -> None:
        """C10: the gated say quotes the words without the end punctuation; the drawer is the side panel."""
        assert router.route("New chat!", SCREEN, no_speech_prob=0.9).say == 'Did you say "New chat"?'
        assert router.route("Open the drawer.", SCREEN).say == "Opened side panel"


def _planner_call(text: str, active: str | None) -> tuple[str, dict[str, Any]]:
    """The first tool the rule planner calls for ``text`` (reviewer B's fake ``run_step``), or ("", {})."""
    from gridwright.agents import rules_planner

    calls: list[tuple[str, dict[str, Any]]] = []

    async def fake_run_step(ctx: Any, who: str, tool: str, args: dict[str, Any], fn: Any) -> tuple[Any, Any]:
        calls.append((tool, dict(args)))
        return {"error": "stub"}, {"tool": tool}

    async def nothing(*args: Any, **kwargs: Any) -> list[Any]:
        return []

    async def empty() -> Hierarchy:
        return Hierarchy()

    ctx = SimpleNamespace(
        thread=SimpleNamespace(entities={"active_feeder": active} if active else {}),
        ui=SimpleNamespace(feeder_form=lambda: None),
        services=SimpleNamespace(hierarchy=SimpleNamespace(search=nothing, get=empty)),
    )
    original = rules_planner.run_step
    rules_planner.run_step = fake_run_step  # type: ignore[assignment]
    try:
        asyncio.run(rules_planner.RulePlanner().reply(ctx, text))  # type: ignore[arg-type]
    finally:
        rules_planner.run_step = original
    return calls[0] if calls else ("", {})


def test_feeders_are_called_by_their_names_aloud() -> None:
    index = FeederIndex.build([FeederName("X-11KV-000310", "HILLTOP 310"), FeederName("Y_11KV_2", "")])
    said = "Load flow on X-11KV-000310, converged. **HILLTOP 310** (`X-11KV-000310`) and Y_11KV_2 (new) are fine (TR-7)."
    assert index.named(said) == (
        "Load flow on HILLTOP 310, converged. **HILLTOP 310** and Y_11KV_2 (new) are fine (TR-7)."
    )


@pytest.mark.parametrize(
    ("heard", "meant"),
    [
        ("Show hilltop 300 and 10 on the diagram.", "Show hilltop 310 on the diagram."),
        ("show hilltop 300 and 20", "show hilltop 300 and 20"),  # no feeder is called that
        ("add transformers of 100 and 63 kVA", "add transformers of 100 and 63 kVA"),
        ("at hilltop 300 and 10 kVA", "at hilltop 300 and 10 kVA"),
        ("make it 300 and 10", "make it 300 and 10"),
    ],
)
def test_a_number_said_with_and_is_one_in_a_feeders_name(heard: str, meant: str) -> None:
    index = FeederIndex.build([FeederName("X-11KV-000310", "HILLTOP 310")])
    assert index.numbers_joined(heard) == meant


def test_route_is_fast_with_thousands_of_feeders() -> None:
    names = [FeederName(f"SUB{i % 300:03d}_11KV_{i:06d}", f"FEEDER {i} NAGAR") for i in range(5000)]
    router = VoiceRouter(builtin_catalogue(), FeederIndex.build([*names, *FEEDERS]))
    utterances = [
        "switch to schematic", "open feeder ashb 8261", "run a load flow", "zoom in",
        "draw a horizontal busbar below the breaker", "open feeder 4321", "open feeder ashbrooke 8261",
        "what if the load grows by twenty percent",
    ]  # fmt: skip
    worst = 0.0
    for heard in utterances * 3:
        started = time.perf_counter()
        router.route(heard, SCREEN)
        worst = max(worst, time.perf_counter() - started)
    assert worst < 0.05, f"slowest route took {worst * 1000:.1f} ms"
    assert router.route("open feeder 4321", SCREEN).slots["feeder"] == "SUB121_11KV_004321"
