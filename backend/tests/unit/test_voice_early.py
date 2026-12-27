"""The answer on the audio and the transcript (gridwright.voice.early): the words confirm a view change that was applied before
they came or not, what was done on a mishearing is taken back, and what the words lack is asked again with both readings."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from gridwright.services.container import Services
from gridwright.voice.agent import LISTENED_S, Outcome
from gridwright.voice.catalogue import builtin_catalogue
from gridwright.voice.context import ScreenContext, parse_context
from gridwright.voice.early import beyond, borne_out, heard_otherwise, ran_together
from gridwright.voice.models import VoiceDecision
from tests.unit.test_voice_agent import SCREEN, FakeLLM, calls, runtime_for

GEO: dict[str, Any] = {"type": "set_view", "view": "geo"}
SCHEMATIC: dict[str, Any] = {"type": "set_view", "view": "schematic"}
HILLTOP: dict[str, Any] = {"type": "focus_feeder", "feeder": "HLTP"}
SHUT_CHAT: dict[str, Any] = {"type": "close_panel", "panel": "chat"}
BREAKER: dict[str, Any] = {"type": "select_elements", "ids": ["breaker:BRK-1"]}


def did(*actions: dict[str, Any], kind: str = "ui") -> VoiceDecision:
    return VoiceDecision(kind=kind, tier=4, actions=list(actions))  # type: ignore[arg-type]


def screen(**fields: Any) -> ScreenContext:
    return parse_context(
        {
            "view": "geo",
            "active_feeder": "RVSD",
            "panels": {
                "chat": True,
                "drawer": True,
                "drawer_tab": "hierarchy",
                "search": False,
                "map_toolbar": True,
            },
            **fields,
        }
    )


class TestBorneOut:
    @pytest.mark.parametrize(
        ("heard", "action"),
        [
            ("Flip to the diagram.", SCHEMATIC),
            ("Let me see the one line drawing.", SCHEMATIC),
            ("Take me back to the geographic view", GEO),
            ("Open Hilltop 310.", HILLTOP),
            ("Can you open hill top 310 in the schematic?", {**HILLTOP, "view": "schematic"}),
            ("I don't need the side panel right now.", {"type": "close_panel", "panel": "drawer"}),
            ("Clear all the panels off the screen.", {"type": "close_panel", "panel": "all"}),
            ("Show me the list of layers", {"type": "open_panel", "panel": "layers"}),
            ("I can't see the whole thing.", {"type": "zoom", "zoom": "fit"}),
            ("Pull back a bit.", {"type": "zoom", "zoom": "out"}),
            ("Make it one hundred and fifty percent.", {"type": "zoom", "zoom": 150}),
            ("zoom to level 15", {"type": "zoom", "zoom": 15}),
            ("Highlight the breaker.", BREAKER),
            ("deselect that", {"type": "clear_selection"}),
            ("Get closer to this one.", {"type": "zoom_to_element", "id": "transformer:TR-2"}),
            ("Details please.", {"type": "open_properties", "id": "transformer:TR-2"}),
            (
                "Colour the map by loading.",
                {"type": "show_overlay", "study_id": "st_1", "overlay": "loading"},
            ),
            ("Hide the results.", {"type": "clear_overlay"}),
        ],
    )
    def test_the_words_say_it(self, heard: str, action: dict[str, Any]) -> None:
        assert borne_out(did(action), builtin_catalogue().normalise(heard))

    @pytest.mark.parametrize(
        ("heard", "action"),
        [
            ("close it again", SHUT_CHAT),
            ("Close the fuse v9 please.", SHUT_CHAT),
            ("I need a 75 kVA transformer behind the breaker.", BREAKER),
            ("map, please", SCHEMATIC),
            ("Go to feeder Hilltop 310.", {**HILLTOP, "view": "schematic"}),
            ("zoom in twice", {"type": "zoom", "zoom": 2}),
            ("call it market", BREAKER),  # "mark" is not said
            ("show the losses", {"type": "show_overlay", "study_id": "st_1", "overlay": "voltage"}),
        ],
    )
    def test_the_words_say_something_else(self, heard: str, action: dict[str, Any]) -> None:
        assert not borne_out(did(action), builtin_catalogue().normalise(heard))

    def test_every_action_needs_its_words(self) -> None:
        both = did(SCHEMATIC, {"type": "zoom", "zoom": "fit"})
        assert borne_out(both, "switch to the schematic and fit it")
        assert not borne_out(both, "switch to the schematic")


class TestBeyond:
    def test_what_is_done_already_is_not_done_again(self) -> None:
        assert beyond(did(SHUT_CHAT), did(SHUT_CHAT), screen()).applied
        rest = beyond(did(SHUT_CHAT, GEO), did(SHUT_CHAT), screen())
        assert (rest.applied, rest.actions) == (False, [GEO])

    @pytest.mark.parametrize(
        ("wrong", "right", "actions"),
        [
            (SHUT_CHAT, BREAKER, [{"type": "open_panel", "panel": "chat"}, BREAKER]),
            (
                {"type": "open_panel", "panel": "search"},
                GEO,
                [{"type": "close_panel", "panel": "search"}, GEO],
            ),
            ({"type": "open_panel", "panel": "layers"}, GEO, [GEO]),  # the side panel was open
            (
                {"type": "close_panel", "panel": "layers"},
                GEO,
                [{"type": "open_panel", "panel": "drawer"}, GEO],
            ),
            (
                {"type": "zoom", "zoom": "out"},
                {"type": "zoom", "zoom": "in"},
                [{"type": "zoom", "zoom": "in"}] * 2,
            ),
            ({"type": "zoom", "zoom": 2}, {"type": "zoom", "zoom": "in"}, [{"type": "zoom", "zoom": "in"}]),
            (SCHEMATIC, SHUT_CHAT, [GEO, SHUT_CHAT]),
            (SCHEMATIC, GEO, [GEO]),
            ({**HILLTOP, "view": "schematic"}, HILLTOP, [GEO]),
            (HILLTOP, {**HILLTOP, "view": "schematic"}, [{**HILLTOP, "view": "schematic"}]),
            (HILLTOP, BREAKER, [{"type": "focus_feeder", "feeder": "RVSD"}, BREAKER]),
            (
                {**HILLTOP, "view": "schematic"},
                BREAKER,
                [{"type": "focus_feeder", "feeder": "RVSD"}, GEO, BREAKER],
            ),
            (BREAKER, SHUT_CHAT, [{"type": "clear_selection"}, SHUT_CHAT]),
            (BREAKER, {"type": "network_changed", "feeder": "RVSD", "ids": []}, None),
            (
                {"type": "show_overlay", "study_id": "s", "overlay": "losses"},
                GEO,
                [{"type": "clear_overlay"}, GEO],
            ),
            ({"type": "zoom_to_element", "id": "breaker:BRK-1"}, GEO, [GEO]),
        ],
    )
    def test_what_should_not_have_been_done_is_taken_back(
        self, wrong: dict[str, Any], right: dict[str, Any], actions: list[dict[str, Any]] | None
    ) -> None:
        put_right = beyond(did(right), did(wrong), screen())
        assert put_right.actions == ([right] if actions is None else actions) and not put_right.applied

    def test_everything_that_was_open_is_opened_again(self) -> None:
        back = beyond(did(GEO), did({"type": "close_panel", "panel": "all"}), screen()).actions
        assert [a.get("panel") for a in back] == ["chat", "drawer", "map_toolbar", None]

    def test_what_was_selected_or_shown_before_comes_back(self) -> None:
        before = screen(
            selection=[{"type": "fuse", "id": "FU-9"}], overlay={"study_id": "st_1", "name": "voltage"}
        )
        assert beyond(did(GEO), did(BREAKER), before).actions[0] == {
            "type": "select_elements",
            "ids": ["fuse:FU-9"],
        }
        assert beyond(did(GEO), did({"type": "clear_overlay"}), before).actions[0] == {
            "type": "show_overlay",
            "study_id": "st_1",
            "overlay": "voltage",
        }

    def test_a_question_or_a_chat_request_comes_after_it(self) -> None:
        asked = beyond(did(kind="none"), did(SHUT_CHAT), screen())
        assert (asked.kind, asked.actions) == ("ui", [{"type": "open_panel", "panel": "chat"}])
        chat = beyond(did(kind="chat"), did(HILLTOP), screen())
        assert chat.kind == "chat" and chat.actions[0]["feeder"] == "RVSD"


class TestHeardOtherwise:
    @pytest.mark.parametrize(
        ("heard", "tool", "arguments"),
        [
            ("Add 320 kVA loads, one on each line.", "add", {"kind": "load", "count": 3, "rating": "20 kVA"}),
            (
                "A battery of 50 kW and 100 kW.",
                "add",
                {"kind": "battery", "rating": "50 kW", "energy": "100 kWh"},
            ),
            ("A 300 kVA arcapacitor bank", "add", {"kind": "capacitor", "rating": "300 kVAr"}),
            ("Make it 50 kVA.", "change", {"property": "rating", "value": "15 kVA"}),
            ("Show ouchpro 8,262 on the map.", "show_feeder", {"feeder": "Ashbrook 8262"}),
            ("Join as three to Riverside.", "connect", {"from": {"id": "S3"}, "to": {"id": "Riverside"}}),
            ("Call it mark it square.", "change", {"property": "name", "value": "Market Square"}),
            ("Zoom to level 50.", "zoom", {"level": 15}),
        ],
    )
    def test_a_number_or_a_name_the_words_lack(
        self, heard: str, tool: str, arguments: dict[str, Any]
    ) -> None:
        assert heard_otherwise(calls((tool, arguments)).tool_calls, heard)

    @pytest.mark.parametrize(
        ("heard", "tool", "arguments"),
        [
            ("Three loads of 20 kVA each.", "add", {"kind": "load", "count": 3, "rating": "20 kVA"}),
            ("a forty kilowatt load", "add", {"kind": "load", "count": 1, "rating": "40 kW"}),
            ("change both to 1,000 kVA", "change", {"property": "rating", "value": "1000 kVA", "count": 2}),
            ("a line of one kilometre", "add", {"kind": "line", "length": "1 km"}),
            ("the rating of TR7 to 75", "change", {"target": {"id": "TR-7"}, "value": "75 kVA"}),
            ("open hill top 310", "show_feeder", {"feeder": "Hilltop 310", "view": "map"}),
            ("Open feeder 1 in the schematic.", "show_feeder", {"feeder": "FEEDER ONE"}),
            ("open hilltop three ten", "show_feeder", {"feeder": "Hilltop 310"}),
            ("put a fuse there", "add", {"kind": "fuse", "at": {"id": "S3", "which": "selected"}}),  # shown
            ("add another line", "add", {"kind": "line", "length": "290 metres"}),  # shown as well
            ("make it vertical", "change", {"property": "orientation", "value": "vertical"}),
            ("use the 50 square conductor for it", "change", {"property": "type", "value": "50 mm2"}),
            ("60 kW of solar", "add", {"kind": "pv", "energy": "60 kWh"}),  # solar stores nothing
            ("it should be 600 kVAR", "change", {"property": "rating", "value": "600 kVA"}),  # not so exact
            ("undo", "undo", {}),
        ],
    )
    def test_the_same_in_other_words(self, heard: str, tool: str, arguments: dict[str, Any]) -> None:
        shown = 'Screen: {"selected": "S3"} Drawing: {"last": ["line S3, 290 m"]}'
        assert not heard_otherwise(calls((tool, arguments)).tool_calls, heard, shown)


class TestRanTogether:
    """Speech-to-text writes two numbers as one; the model that listened kept them apart."""

    @staticmethod
    def ran(
        words: str, ours: dict[str, Any], theirs: dict[str, Any], tool: str = "add", other: str = ""
    ) -> bool:
        return ran_together(calls((tool, ours)).tool_calls, calls((other or tool, theirs)).tool_calls, words)

    @pytest.mark.parametrize(
        ("words", "tool", "ours", "theirs"),
        [
            ("Add 320 kVA loads.", "add", {"rating": "320 kVA"}, {"count": 3, "rating": "20 kVA"}),
            ("250 kVA loads on S3", "add", {"rating": "250 kVA", "at": {"id": "S3"}},
             {"count": 2, "rating": "50 kVA", "at": {"id": "S3"}}),
            ("Set the tap of TR 7-2.", "change", {"target": {"id": "TR 7-2"}, "property": "tap position"},
             {"target": {"id": "TR-7"}, "property": "tap position", "value": "2"}),
        ],
    )  # fmt: skip
    def test_two_numbers_in_one(
        self, words: str, tool: str, ours: dict[str, Any], theirs: dict[str, Any]
    ) -> None:
        assert self.ran(words, ours, theirs, tool)

    def test_anything_else_is_not(self) -> None:
        three, one = {"count": 3, "rating": "20 kVA"}, {"rating": "320 kVA"}
        assert not self.ran("Add a 320 kVA load.", one, three)  # one of them, whatever was understood
        assert not self.ran("Add 320 kVA loads.", one, {"count": 3, "rating": "25 kVA"})
        assert not self.ran("320 kVA loads at S3", {**one, "at": {"id": "S3"}}, three)  # they lack S3
        assert not self.ran("Add 320 kVA loads.", one, one)
        assert not self.ran("Make them 320 kVA.", {"value": "320 kVA"}, three, "change", "add")


class TestBothReadings:
    """The transcript is decided on again when the model that listened heard something else."""

    BANK = ("add", {"kind": "capacitor", "rating": "300 kVAr"})
    GARBLED = "A 300 kVA arcapacitor bank."
    HEARD = ("add", {"kind": "capacitor", "rating": "300 kVA"})  # what the reading model makes of that

    @staticmethod
    def listened(*pairs: tuple[str, dict[str, Any]], after_s: float = 0.0) -> asyncio.Task[Outcome]:
        async def answer() -> Outcome:
            await asyncio.sleep(after_s)
            return Outcome(None, calls=calls(*pairs).tool_calls)

        return asyncio.create_task(answer())

    async def decide(self, services: Services, llm: FakeLLM, said: str, early: asyncio.Task[Outcome]) -> Any:
        rt = runtime_for(services, llm)
        await asyncio.sleep(0)
        agent, carried = rt.agent(), []
        assert agent is not None

        async def carry_out(wanted: Any, *args: Any, **kwargs: Any) -> Outcome:
            carried.append([[c.name, c.arguments] for c in wanted])
            return Outcome(did(GEO), stuck=any(c.arguments.get("id") == "?" for c in wanted))

        agent.carry_out = carry_out  # type: ignore[method-assign]
        await rt.decide(said, SCREEN, early=early)
        return carried

    async def test_a_number_heard_otherwise(self, services: Services) -> None:
        llm = FakeLLM(calls(self.HEARD), calls(self.BANK))
        done = await self.decide(services, llm, self.GARBLED, self.listened(self.BANK))
        assert done == [[list(self.BANK)]]
        note = llm.calls[1]["messages"][1]["content"][-1]["text"]
        assert 'understood: add(kind="capacitor", rating="300 kVAr").' in note
        assert [c["role"] for c in llm.calls] == ["voice_text", "voice_text"]

    async def test_no_second_request_when_they_agree(self, services: Services) -> None:
        llm = FakeLLM(calls(self.BANK))  # it made sense of the words by itself
        assert await self.decide(services, llm, self.GARBLED, self.listened(self.BANK)) == [[list(self.BANK)]]
        assert len(llm.calls) == 1

    async def test_numbers_that_ran_together_need_none(self, services: Services) -> None:
        three = ("add", {"kind": "load", "count": 3, "rating": "20 kVA", "each": True})
        llm = FakeLLM(calls(("add", {"kind": "load", "rating": "320 kVA", "each": True})))
        said = "Add 320 kVA loads, one on each line."
        assert await self.decide(services, llm, said, self.listened(three)) == [[list(three)]]
        assert len(llm.calls) == 1

    async def test_the_first_answer_stands_when_there_is_no_other(self, services: Services) -> None:
        llm = FakeLLM(calls(self.HEARD), TimeoutError())
        done = await self.decide(services, llm, self.GARBLED, self.listened(self.BANK))
        assert done == [[list(self.HEARD)]]

    async def test_only_an_edit_waits_for_it_and_not_for_long(self, services: Services) -> None:
        loop = asyncio.get_running_loop()
        for answer, waits in ((self.HEARD, True), (("zoom", {"step": "in"}), False)):
            llm, started = FakeLLM(calls(answer)), loop.time()
            early = self.listened(self.BANK, after_s=30)
            assert await self.decide(services, llm, self.GARBLED, early) == [[list(answer)]]
            await asyncio.sleep(0)
            assert (loop.time() - started >= LISTENED_S) is waits and early.cancelled()

    async def test_what_could_not_be_done_is_asked_again(self, services: Services) -> None:
        nowhere, tap = ("select", {"id": "?"}), ("select", {"id": "TR-7"})
        llm = FakeLLM(calls(nowhere), calls(tap))
        assert await self.decide(services, llm, "select TR 7", self.listened(tap)) == [
            [list(nowhere)],
            [list(tap)],
        ]
        llm = FakeLLM(calls(nowhere))  # the model that listened has nothing to say
        assert await self.decide(services, llm, "select TR 7", self.listened()) == [[list(nowhere)]]


class TestDecided:
    """The transcript of an utterance whose view change is on screen already."""

    async def test_the_words_are_asked_about_when_they_do_not_say_it(self, services: Services) -> None:
        llm = FakeLLM(calls(("select", {"target": {"kind": "breaker"}})))
        d = await runtime_for(services, llm).decide("get me the breaker", SCREEN, applied=did(SHUT_CHAT))
        assert d.actions == [{"type": "open_panel", "panel": "chat"}, BREAKER] and not d.applied

    async def test_no_second_request_when_they_do(self, services: Services) -> None:
        llm = FakeLLM()
        d = await runtime_for(services, llm).decide("I want the chat gone", SCREEN, applied=did(SHUT_CHAT))
        assert d.applied and llm.calls == []

    async def test_a_step_that_was_not_heard_is_added(self, services: Services) -> None:
        llm = FakeLLM(calls(("close_panel", {"panel": "chat"}), ("zoom", {"step": "in"})))
        said = "get the chat out of my way, then zoom in a lot"
        d = await runtime_for(services, llm).decide(said, SCREEN, applied=did(SHUT_CHAT))
        assert d.actions == [{"type": "zoom", "zoom": "in"}]

    async def test_an_exact_command_puts_it_right_without_a_model(self, services: Services) -> None:
        llm = FakeLLM()
        d = await runtime_for(services, llm, mode="cost_saver").decide(
            "zoom in", SCREEN, applied=did(SHUT_CHAT)
        )
        assert d.actions == [{"type": "open_panel", "panel": "chat"}, {"type": "zoom", "zoom": "in"}]
        assert llm.calls == []

    async def test_what_was_done_stands_when_no_model_answers(self, services: Services) -> None:
        d = await runtime_for(services, FakeLLM(TimeoutError())).decide(
            "get me the breaker", SCREEN, applied=did(SHUT_CHAT)
        )
        assert d.applied and d.actions == [SHUT_CHAT]
