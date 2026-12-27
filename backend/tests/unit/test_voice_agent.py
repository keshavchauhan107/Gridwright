"""The voice agent (docs/voice-agent.md): the utterance audio, targets resolved by code, the decisions the checked tool
calls become, what never goes to the model, the fallbacks, and the stream that starts it on speech_end. Drawing by voice is
tested in test_voice_drawing.py (the core) and test_voice_drawing_session.py (whole conversations)."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import time
import wave
from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.domain.enums import DeviceType, EquipmentType
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.network import Device, FeederNetwork, Node, Section
from gridwright.llm.allowance import FreeAllowanceError
from gridwright.llm.gateway import LLMResponse, ToolCall
from gridwright.main import create_app
from gridwright.services.container import Services
from gridwright.services.gridwright_voice_client import GridVoiceClient
from gridwright.store.memory import MemoryStore
from gridwright.voice.context import parse_context
from gridwright.voice.drawing.state import Pending
from gridwright.voice.early import view_only
from gridwright.voice.media import PcmRing, wav
from gridwright.voice.models import VoiceDecision
from gridwright.voice.runtime import ALLOWANCE_NOTICE, Session, VoiceRuntime, voice_runtime
from gridwright.voice.selectors import Element, Target, elements, parse_target, resolve
from gridwright.voice.slots import FeederIndex, FeederName
from gridwright.voice.tools import TOOL_NAMES, TOOLS
from tests.unit.test_voice_router import FEEDERS

SCREEN: dict[str, Any] = {
    "view": "geo",
    "active_feeder": "RVSD-11KV-000001",
    "active_feeder_name": "FEEDER ONE",
    "panels": {"chat": True, "drawer": True},
}
ELEMENTS = [
    Element("node:N1", "busbar", "N1", "BUS 11KV", order=0),
    Element("breaker:BRK-1", "breaker", "BRK-1", order=1),
    Element("transformer:TR-1", "transformer", "TR-1", "School road", rating_kva=250, order=2),
    Element("transformer:TR-2", "transformer", "TR-2", rating_kva=250, order=3),
    Element("transformer:TR-7", "transformer", "TR-7", rating_kva=630, order=4),
    Element("section:S9", "cable", "C9", order=5),
]


def calls(*pairs: tuple[str, dict[str, Any]]) -> LLMResponse:
    """A reply that calls these tools, in order."""
    return LLMResponse(
        tool_calls=[ToolCall(f"c{i}", name, args, json.dumps(args)) for i, (name, args) in enumerate(pairs)]
    )


class FakeLLM:
    """The voice model: each step is a reply, an exception to raise, or ``(delay_s, reply)``. ``hears`` and ``sees``: what
    ``accepts`` answers for the audio and for pictures (as the gateway's capability registry would)."""

    def __init__(self, *steps: Any, hears: bool | None = True, sees: bool | None = False) -> None:
        self.steps = list(steps)
        self.calls: list[dict[str, Any]] = []
        self.hears, self.sees = hears, sees

    async def chat(
        self, messages: Any, *, tools: Any = None, role: Any = "planner", **kw: Any
    ) -> LLMResponse:
        self.calls.append({"messages": list(messages), "tools": tools, "role": role, **kw})
        step = self.steps.pop(0) if self.steps else LLMResponse()
        if isinstance(step, tuple):
            await asyncio.sleep(step[0])
            step = step[1]
        if isinstance(step, BaseException):
            raise step
        return cast(LLMResponse, step)

    def accepts(self, role: str, kind: str) -> bool | None:
        return self.hears if kind == "audio" else self.sees

    def user_text(self, call: int = -1) -> str:
        return str(self.calls[call]["messages"][1]["content"][0]["text"])

    def audio(self, call: int = -1) -> bytes | None:
        parts = self.calls[call]["messages"][1]["content"]
        audio = [p for p in parts if p["type"] == "input_audio"]
        return base64.b64decode(audio[0]["input_audio"]["data"]) if audio else None


def runtime_for(services: Services, llm: Any, mode: str = "llm_first") -> VoiceRuntime:
    services.settings.voice_agent = mode  # type: ignore[assignment]
    services.extras["llm"] = llm
    runtime = VoiceRuntime(services)
    runtime.router.feeders = FeederIndex.build(FEEDERS)
    runtime._loaded_at = time.monotonic() + 3600  # the index above, not the store's (no refresh)

    async def fake_elements(feeder: str | None) -> list[Element]:
        return list(ELEMENTS) if feeder else []

    runtime.elements = fake_elements  # type: ignore[method-assign]
    return runtime


# --- the utterance audio --------------------------------------------------------------------------------------


class TestMedia:
    def test_the_ring_cuts_by_the_audio_clock_and_forgets_the_oldest(self) -> None:
        ring = PcmRing(seconds=1.0)
        first, second, third = b"\x01\x00" * 8000, b"\x02\x00" * 8000, b"\x03\x00" * 8000  # 0.5 s each
        ring.append(first)
        ring.append(second)
        assert ring.clip(0, 500) == first and ring.clip(500, 1000) == second
        ring.append(third)  # only one second is kept: the first half-second is gone
        assert ring.total_ms == 1500
        assert ring.clip(0, 400) == b""
        assert ring.clip(0, 1000) == second  # what is left of the span
        assert ring.clip(1000, 1500, pad_ms=100) == b"\x02\x00" * 1600 + third  # padded, within what is kept
        assert ring.clip(1400, 2000) == b"\x03\x00" * 1600  # not received yet: up to the end

    def test_odd_bytes_never_split_a_sample(self) -> None:
        ring = PcmRing(seconds=0.001)  # 16 samples
        ring.append(b"\x05" * 33)
        assert len(ring.clip(0, 10)) % 2 == 0

    def test_wav_is_16_khz_mono_pcm16(self) -> None:
        pcm = b"\x10\x00\x20\x00" * 100
        with wave.open(io.BytesIO(wav(pcm))) as w:
            assert (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) == (
                1,
                2,
                16000,
                200,
            )
            assert w.readframes(200) == pcm


# --- targets --------------------------------------------------------------------------------------------------


class TestSelectors:
    def test_elements_of_a_network_with_ratings_from_the_library(self) -> None:
        net = FeederNetwork(
            feeder_code="F1",
            head_node_id="N1",
            nodes=[Node(id="N1", label="BUS A"), Node(id="N2"), Node(id="N3")],
            sections=[
                Section(id="S1", from_node="N1", to_node="N2"),
                Section(id="S2", from_node="N1", to_node="N3"),
            ],
            devices=[
                Device(id="TR-1", type=DeviceType.TRANSFORMER, section_id="S1", equipment_id="TX250"),
                Device(id="C1", type=DeviceType.CABLE, section_id="S2"),
            ],
        )
        library = EquipmentLibrary(
            items=[Equipment(type=EquipmentType.TRANSFORMER, id="TX250", rated_kva=250)]
        )
        found = {e.ref: e for e in elements(net, library)}
        assert found["node:N1"].kind == "busbar" and found["node:N2"].kind == "node"
        assert found["transformer:TR-1"].rating_kva == 250
        assert found["section:S2"].kind == "cable"  # a conductor is named by its section, as the map draws it

    def test_one_match_by_kind_and_rating(self) -> None:
        r = resolve(Target(kind="transformer", rating_kva=630), ELEMENTS, parse_context(SCREEN))
        assert r.refs == ["transformer:TR-7"] and r.names == {"transformer:TR-7": "TR-7"}

    def test_several_matches_ask_which_unless_all_or_an_ordinal(self) -> None:
        screen = parse_context(SCREEN)
        asked = resolve(Target(kind="transformer", rating_kva=250), ELEMENTS, screen)
        assert not asked.ok and asked.question == "Which one: School road or TR-2?"
        every = resolve(Target(kind="transformer", all=True), ELEMENTS, screen)
        assert every.refs == ["transformer:TR-1", "transformer:TR-2", "transformer:TR-7"]
        second = resolve(Target(kind="transformer", rating_kva=250, ordinal=2), ELEMENTS, screen)
        assert second.refs == ["transformer:TR-2"]
        last = resolve(Target(kind="transformer", ordinal=-1), ELEMENTS, screen)
        assert last.refs == ["transformer:TR-7"]
        assert "only 3" in (resolve(Target(kind="transformer", ordinal=5), ELEMENTS, screen).missing or "")

    def test_ids_and_labels_said_loosely(self) -> None:
        screen = parse_context(SCREEN)
        assert resolve(Target(id="TR 7"), ELEMENTS, screen).refs == ["transformer:TR-7"]
        assert resolve(Target(label="school"), ELEMENTS, screen).refs == ["transformer:TR-1"]
        assert resolve(Target(kind="line"), ELEMENTS, screen).refs == ["section:S9"]  # a cable is a line
        assert resolve(Target(kind="busbar"), ELEMENTS, screen).refs == ["node:N1"]
        for name in ("breaker", "the breaker"):  # a kind given as an id or a name
            assert resolve(Target(id=name), ELEMENTS, screen).refs == ["breaker:BRK-1"]
            assert resolve(Target(kind="breaker", label=name), ELEMENTS, screen).refs == ["breaker:BRK-1"]

    def test_misheard_letters_with_the_right_kind_and_number(self) -> None:
        screen = parse_context(SCREEN)

        def refs(kind: str | None, name: str) -> list[str]:
            return resolve(Target(kind=kind, id=name), ELEMENTS, screen).refs

        assert refs("transformer", "DR 7") == ["transformer:TR-7"]
        assert refs("breaker", "PRK 1") == ["breaker:BRK-1"]  # not TR-1
        assert refs("transformer", "TR 70") == refs("breaker", "BRK 7") == refs(None, "DR 7") == []
        assert refs("transformer", "TR 7-2") == []  # two numbers: which of them is it?

    def test_nothing_is_guessed(self) -> None:
        screen = parse_context(SCREEN)
        assert resolve(Target(kind="fuse"), ELEMENTS, screen).missing == "There is no fuse on this feeder"
        assert resolve(Target(kind="transformer", rating_kva=400), ELEMENTS, screen).missing == (
            "There is no 400 kVA transformer on this feeder"
        )
        assert resolve(Target(kind="fuse"), [], parse_context({})).missing == "Open a feeder first"

    def test_selected_means_what_is_selected(self) -> None:
        screen = parse_context({**SCREEN, "selected": {"type": "breaker", "id": "BRK-1"}})
        assert resolve(Target(which="selected"), ELEMENTS, screen).refs == ["breaker:BRK-1"]
        assert (
            resolve(Target(which="selected"), ELEMENTS, parse_context(SCREEN)).missing
            == "Nothing is selected"
        )

    def test_selected_added_to_a_description_does_not_hide_the_element(self) -> None:
        """The free model often adds which=selected to "the 630 kVA transformer": a description that fits nothing
        selected is resolved as a description; one that fits the selection keeps it."""
        named = Target(which="selected", kind="transformer", rating_kva=630)
        assert resolve(named, ELEMENTS, parse_context(SCREEN)).refs == ["transformer:TR-7"]
        screen = parse_context({**SCREEN, "selection": [{"type": "transformer", "id": "TR-2"}]})
        assert resolve(Target(which="selected", kind="transformer"), ELEMENTS, screen).refs == [
            "transformer:TR-2"
        ]

    def test_the_models_argument_is_parsed_defensively(self) -> None:
        assert parse_target("it") == Target(which="selected")
        assert parse_target("TR-7") == Target(id="TR-7")
        assert parse_target({"kind": "Transformer", "rating_kva": "630 kVA"}) == Target(
            kind="transformer", rating_kva=630
        )
        assert (
            parse_target({"kind": "dragon"}) is None
            and parse_target(None) is None
            and parse_target({}) is None
        )


# --- decisions ------------------------------------------------------------------------------------------------


class TestDecisions:
    async def test_control_words_and_noise_never_reach_the_model(self, services: Services) -> None:
        llm = FakeLLM()
        rt = runtime_for(services, llm)
        confirm = await rt.decide("confirm", SCREEN)
        assert (confirm.kind, confirm.control, confirm.tier) == ("control", "confirm", 1)
        assert (await rt.decide("uh", SCREEN)).kind == "none"
        doubtful = await rt.decide(
            "Yes.", SCREEN, no_speech_prob=0.9
        )  # held by the gate: still not the model's
        assert doubtful.kind == "none" and doubtful.low_confidence
        assert (await rt.decide("stop listening", SCREEN)).control == "stop"
        assert llm.calls == []

    async def test_ui_tools_become_a_tier_4_ui_decision(self, services: Services) -> None:
        llm = FakeLLM(calls(("close_panel", {"panel": "chat"}), ("zoom", {"step": "in"})))
        d = await runtime_for(services, llm).decide("get rid of the chatbot and zoom in a bit", SCREEN)
        assert (d.kind, d.tier, d.command_id) == ("ui", 4, None)
        assert d.actions == [{"type": "close_panel", "panel": "chat"}, {"type": "zoom", "zoom": "in"}]
        assert d.say == "Closed chat · Zoomed in" and d.text == "get rid of the chatbot and zoom in a bit"
        call = llm.calls[0]
        assert call["role"] == "voice_text" and call["tools"] is TOOLS and call["temperature"] == 0.0
        assert call["messages"][0]["role"] == "system"
        # approvals are the catalogue's: the model has no tool for them
        assert not {n for n in TOOL_NAMES if re.search("approve|confirm|reject|cancel|delete", n)}
        assert (
            "Screen: " in llm.user_text()
            and 'Heard (speech-to-text, may have errors): "get rid' in llm.user_text()
        )

    async def test_panels_by_their_id_or_their_spoken_name(self, services: Services) -> None:
        llm = FakeLLM(
            calls(("close_panel", {"panel": "map_toolbar"}), ("open_panel", {"panel": "side panel"})),
            calls(("open_panel", {"panel": "the cupboard"})),
        )
        rt = runtime_for(services, llm)
        d = await rt.decide("get rid of the toolbar and open the side panel", SCREEN)
        assert d.actions == [
            {"type": "close_panel", "panel": "map_toolbar"},
            {"type": "open_panel", "panel": "drawer"},
        ]
        assert d.say == "Closed toolbar · Opened side panel"
        assert (await rt.decide("open the cupboard", SCREEN)).say == "I don't know that panel"

    async def test_feeders_are_resolved_strictly_and_the_map_is_the_geo_view(
        self, services: Services
    ) -> None:
        llm = FakeLLM(
            calls(("show_feeder", {"feeder": "hilltop 310", "view": "map"})),
            calls(("show_feeder", {"feeder": "nowhere road"})),
        )
        rt = runtime_for(services, llm)
        d = await rt.decide("show hilltop three ten on the map", SCREEN)
        assert d.actions == [{"type": "focus_feeder", "feeder": "HLTW_11KV_000310", "view": "geo"}]
        assert d.say == "Opening HILLTOP 310"
        missing = await rt.decide("show nowhere road", SCREEN)
        assert (missing.kind, missing.say) == ("none", 'I could not find a feeder called "nowhere road"')

    async def test_a_feeder_whose_name_has_the_word_feeder_in_it(self, services: Services) -> None:
        """For "open feeder one" the model passes "1", and a second feeder has a 1 in its name."""
        llm = FakeLLM(*(calls(("show_feeder", {"feeder": said})) for said in ("1", "one", "feeder 1", "2")))
        rt = runtime_for(services, llm)
        rt.router.feeders = FeederIndex.build([*FEEDERS, FeederName("MAPL-11KV-027403", "ASHBOURNE -1")])
        assert rt.router.feeders.match("1") is None
        for _ in range(3):
            opened = await rt.decide("open feeder one", SCREEN)
            assert opened.actions == [{"type": "focus_feeder", "feeder": "RVSD-11KV-000001"}]
        assert (await rt.decide("open feeder two", SCREEN)).say == 'I could not find a feeder called "2"'

    async def test_targets_are_resolved_by_code(self, services: Services) -> None:
        llm = FakeLLM(
            calls(
                ("select", {"target": {"kind": "transformer", "rating_kva": 630}}),
                ("open_panel", {"panel": "properties", "target": {"kind": "transformer", "rating_kva": 630}}),
                ("zoom_to", {"target": {"id": "TR 7"}}),
            )
        )
        d = await runtime_for(services, llm).decide(
            "select the 630 kVA transformer and open its properties", SCREEN
        )
        assert d.actions == [
            {"type": "select_elements", "ids": ["transformer:TR-7"]},
            {"type": "open_properties", "id": "transformer:TR-7"},
            {"type": "zoom_to_element", "id": "transformer:TR-7"},
        ]
        assert d.say == "Selected TR-7 · Properties of TR-7 · Zoomed to TR-7"

    async def test_the_calls_of_one_sentence_build_on_each_other(self, services: Services) -> None:
        its = {"panel": "properties", "target": {"which": "selected"}}
        llm = FakeLLM(
            calls(("select", {"target": {"kind": "breaker"}}), ("open_panel", its)),
            calls(("show_feeder", {"feeder": "hilltop 310"}), ("select", {"target": {"kind": "breaker"}})),
            calls(("set_view", {"view": "schematic"}), ("zoom", {"step": "in", "percent": 150})),
        )
        rt = runtime_for(services, llm)
        asked: list[str | None] = []

        async def elements_of(feeder: str | None) -> list[Element]:
            asked.append(feeder)
            here = feeder == SCREEN["active_feeder"]
            return list(ELEMENTS) if here else [Element("breaker:CB-9", "breaker", "CB-9")]

        rt.elements = elements_of  # type: ignore[method-assign]
        d = await rt.decide("select the breaker and show me its details", SCREEN)
        assert d.actions[-1] == {"type": "open_properties", "id": "breaker:BRK-1"}
        d = await rt.decide("open hilltop 310 and select the breaker", SCREEN)  # the other feeder's breaker
        assert d.actions[-1] == {"type": "select_elements", "ids": ["breaker:CB-9"]}
        assert asked == [SCREEN["active_feeder"], "HLTW_11KV_000310"]
        d = await rt.decide("switch to the schematic and make it 150 percent", SCREEN)
        assert d.actions[-1] == {"type": "zoom", "zoom": 150}  # the value said, not the step beside it

    async def test_nothing_runs_on_the_wrong_feeder(self, services: Services) -> None:
        """A feeder that is not found ends the reply: the load flow was meant for it, not for the one on screen."""
        flow = ("plan_network", {"request": "Run a load flow on this feeder"})
        llm = FakeLLM(calls(("show_feeder", {"feeder": "nowhere road"}), flow))
        d = await runtime_for(services, llm).decide("open nowhere road and run a load flow", SCREEN)
        assert (d.kind, d.chat_text) == ("none", None)
        assert d.say == 'I could not find a feeder called "nowhere road"'

    async def test_selected_with_nothing_selected_falls_back_to_the_kind_heard(
        self, services: Services
    ) -> None:
        llm = FakeLLM(
            calls(("open_panel", {"panel": "properties", "target": {"which": "selected"}})),
            calls(("open_panel", {"panel": "properties", "target": {"which": "selected"}})),
        )
        rt = runtime_for(services, llm)
        d = await rt.decide("open the properties of the breaker", SCREEN)
        assert d.actions == [{"type": "open_properties", "id": "breaker:BRK-1"}]
        none = await rt.decide("open its properties", SCREEN)  # no kind said: nothing is guessed
        assert (none.kind, none.say) == ("none", "Nothing is selected")

    async def test_an_ambiguous_target_is_a_question_and_the_next_turn_sees_it(
        self, services: Services
    ) -> None:
        target = {"kind": "transformer", "rating_kva": 250}
        llm = FakeLLM(
            calls(("zoom", {"step": "in"}), ("select", {"target": target}), ("zoom", {"step": "fit"})),
            calls(("select", {"target": {**target, "ordinal": 2}})),
        )
        rt = runtime_for(services, llm)
        session = rt.session()
        asked = await rt.decide("zoom in, select the 250 kVA transformer and fit it", SCREEN, session=session)
        assert (asked.kind, asked.ask) == ("ui", "answer")
        assert asked.actions == [{"type": "zoom", "zoom": "in"}]  # what came before the question is done
        assert asked.say == "Zoomed in · Which one: School road or TR-2?"
        picked = await rt.decide("the one that is not at the school", SCREEN, session=session)
        assert picked.actions == [
            {"type": "select_elements", "ids": ["transformer:TR-2"]},
            {"type": "zoom", "zoom": "fit"},  # and what came after it goes on
        ]
        told = llm.user_text()
        assert (
            'Recent: [{"heard": "zoom in, select the 250 kVA transformer and fit it", "did": "Zoomed in'
            in told
        )
        assert (
            '"app_asked": "Which one: School road or TR-2?"' in told and '"about": {"tool": "select"' in told
        )

    async def test_a_short_answer_needs_no_model(self, services: Services) -> None:
        llm = FakeLLM(calls(("select", {"target": {"kind": "transformer", "rating_kva": 250}})))
        rt = runtime_for(services, llm)
        session = rt.session()
        await rt.decide("select the 250 kVA transformer", SCREEN, session=session)
        picked = await rt.decide("the second one", SCREEN, session=session)
        assert picked.actions == [{"type": "select_elements", "ids": ["transformer:TR-2"]}]
        assert len(llm.calls) == 1 and not session.drawing.asking

    async def test_a_session_belongs_to_a_browser_tab(self, services: Services) -> None:
        rt = runtime_for(services, FakeLLM())
        first = rt.session("tab-1", "thread-1")
        assert rt.session("tab-1") is first and first.thread_id == "thread-1"
        assert rt.session("tab-2") is not first and rt.session() is not rt.session()
        for n in range(70):  # the oldest tabs are forgotten
            rt.session(f"other-{n}")
        assert rt.session("tab-1") is not first

    async def test_planning_work_goes_to_the_chat_after_the_ui_actions(self, services: Services) -> None:
        request = "Run a load flow on feeder HLTW_11KV_000310"
        llm = FakeLLM(
            calls(("show_feeder", {"feeder": "hilltop 310"}), ("plan_network", {"request": request}))
        )
        d = await runtime_for(services, llm).decide("open hilltop 310 and run a load flow", SCREEN)
        assert (d.kind, d.tier, d.chat_text, d.model) == ("chat", 4, request, None)
        assert d.actions == [{"type": "focus_feeder", "feeder": "HLTW_11KV_000310"}]

    async def test_an_unsure_transcript_starts_no_chat_turn(self, services: Services) -> None:
        llm = FakeLLM(calls(("plan_network", {"request": "Delete everything"})))
        d = await runtime_for(services, llm).decide("delete everything", SCREEN, no_speech_prob=0.9)
        assert (d.kind, d.low_confidence, d.say) == ("none", True, 'Did you say "delete everything"?')

    async def test_answers_in_words_and_unusable_replies(self, services: Services) -> None:
        llm = FakeLLM(
            LLMResponse(content="Nothing is selected on FEEDER ONE."),
            calls(("delete_feeder", {"feeder": "F1"})),  # not one of its tools: ignored
        )
        rt = runtime_for(services, llm)
        answered = await rt.decide("how big is it", SCREEN)
        assert (answered.kind, answered.say) == ("none", "Nothing is selected on FEEDER ONE.")
        ignored = await rt.decide("delete this feeder", SCREEN)
        assert (ignored.kind, ignored.tier, ignored.chat_text) == (
            "chat",
            3,
            "delete this feeder",
        )  # the catalogue's

    async def test_a_tool_call_written_as_text_is_still_a_tool_call(self, services: Services) -> None:
        llm = FakeLLM(
            LLMResponse(content='close_panel(panel="chat")\nzoom(step=in)'),
            LLMResponse(content='close_panel(panel="chat"); zoom(step="in")'),  # both on one line
            LLMResponse(content="delete_feeder(feeder=F1)"),  # not one of its tools: stays text
        )
        rt = runtime_for(services, llm)
        d = await rt.decide("close the chat and zoom in", SCREEN)
        assert d.actions == [{"type": "close_panel", "panel": "chat"}, {"type": "zoom", "zoom": "in"}]
        assert (await rt.decide("close the chat and zoom in", SCREEN)).actions == d.actions
        other = await rt.decide("remove this feeder", SCREEN)
        assert (other.kind, other.say) == ("none", "delete_feeder(feeder=F1)")

    async def test_words_that_are_no_request_do_nothing(self, services: Services) -> None:
        d = await runtime_for(services, FakeLLM(calls(("nothing", {})))).decide("oh right, thanks", SCREEN)
        assert (d.kind, d.tier, d.say, d.actions) == ("none", 4, None, [])  # and no chat turn

    def test_what_may_go_before_the_transcript(self) -> None:
        screen = parse_context(SCREEN)

        def may(kind: str, *actions: dict[str, Any]) -> bool:
            return view_only(VoiceDecision(kind=cast(Any, kind), actions=list(actions)), screen)

        assert may(
            "ui", {"type": "zoom", "zoom": "in"}, {"type": "focus_feeder", "feeder": "HLTW_11KV_000310"}
        )
        assert not may("ui", {"type": "focus_feeder", "feeder": SCREEN["active_feeder"]})  # already on screen
        assert not may("ui", {"type": "download"}) and not may("ui")
        assert not may("chat", {"type": "zoom", "zoom": "in"}) and not may("none")
        assert not may("ui", {"type": "network_changed", "feeder": "F"})
        asks = VoiceDecision(kind="ui", actions=[{"type": "zoom", "zoom": "in"}], ask="answer")
        assert not view_only(asks, screen)  # its question is remembered with the transcript's decision

    async def test_failures_fall_back_to_the_catalogue(self, services: Services) -> None:
        llm = FakeLLM(
            DependencyUnavailableError("All LLM providers failed"), (0.3, calls(("zoom", {"step": "in"})))
        )
        rt = runtime_for(services, llm)
        d = await rt.decide("switch to schematic", SCREEN)
        assert (d.kind, d.tier, d.actions) == ("ui", 1, [{"type": "set_view", "view": "schematic"}])
        services.settings.voice_agent_timeout_seconds = 0.05
        rt._agent = None  # rebuilt with the shorter timeout
        slow = await rt.decide("how many feeders are there", SCREEN)
        assert (slow.kind, slow.tier) == ("chat", 3)

    async def test_a_stalled_call_is_hedged_and_the_first_answer_wins(self, services: Services) -> None:
        stalled, quick = (5.0, calls(("zoom", {"step": "out"}))), calls(("zoom", {"step": "in"}))
        services.settings.voice_agent_hedge_seconds = 0.05
        llm = FakeLLM(stalled, quick)
        d = await runtime_for(services, llm).decide("zoom in", SCREEN)
        assert (
            d.actions == [{"type": "zoom", "zoom": "in"}] and len(llm.calls) == 2
        )  # the second request answered
        third = FakeLLM(stalled, stalled, quick)
        d = await runtime_for(services, third).decide("zoom in", SCREEN)
        assert d.actions == [{"type": "zoom", "zoom": "in"}] and len(third.calls) == 3
        assert [c["role"] for c in third.calls] == ["voice_text", "voice", "voice_text"]
        services.settings.voice_agent_hedge_seconds = 0.0
        one = FakeLLM(calls(("zoom", {"step": "in"})))
        await runtime_for(services, one).decide("zoom in", SCREEN)
        assert len(one.calls) == 1  # hedging off: one request

    async def test_a_sentence_with_more_steps_than_the_answer_is_asked_again(
        self, services: Services
    ) -> None:
        said, one = "go to the schematic and zoom in", calls(("set_view", {"view": "schematic"}))
        both = calls(("set_view", {"view": "schematic"}), ("zoom", {"step": "in"}))
        first, second = {"type": "set_view", "view": "schematic"}, {"type": "zoom", "zoom": "in"}
        llm = FakeLLM(one, both)
        assert (await runtime_for(services, llm).decide(said, SCREEN)).actions == [first, second]
        assert [c["role"] for c in llm.calls] == ["voice_text", "voice_text"]
        parts = llm.calls[1]["messages"][1]["content"]
        assert parts[:-1] == llm.calls[0]["messages"][1]["content"]
        assert "only set_view" in parts[-1]["text"]
        # no better the second time, or no second answer: what there is counts
        used_up = FreeAllowanceError("free-model allowance for today is used up")
        for again in (one, LLMResponse(content="Done"), used_up):
            assert (await runtime_for(services, FakeLLM(one, again)).decide(said, SCREEN)).actions == [first]
        # nothing missing, or no time left: one request
        full = FakeLLM(both)
        await runtime_for(services, full).decide(said, SCREEN)
        services.settings.voice_agent_timeout_seconds = 1.5
        late = FakeLLM(one, both)
        await runtime_for(services, late).decide(said, SCREEN)
        assert len(full.calls) == len(late.calls) == 1

    async def test_the_transcript_is_read_with_the_units_as_they_are_written(
        self, services: Services
    ) -> None:
        llm = FakeLLM(calls(("ask_user", {"question": "Where?"})))
        d = await runtime_for(services, llm).decide("Add a 100 kV-a-transformer.", SCREEN)
        assert d.text == "Add a 100 kVA transformer." and "100 kVA transformer" in llm.user_text()

    async def test_a_used_up_allowance_is_said_once_a_minute(self, services: Services) -> None:
        used_up = FreeAllowanceError("free-model allowance for today is used up")
        rt = runtime_for(services, FakeLLM(used_up, used_up))
        first = await rt.decide("switch to schematic", SCREEN)
        assert first.tier == 1 and (first.say or "").startswith(ALLOWANCE_NOTICE)
        assert (await rt.decide("switch to schematic", SCREEN)).say == "Schematic view"

    async def test_cost_saver_lets_exact_commands_skip_the_model(self, services: Services) -> None:
        llm = FakeLLM(calls(("close_panel", {"panel": "chat"})))
        rt = runtime_for(services, llm, mode="cost_saver")
        assert (await rt.decide("switch to schematic", SCREEN)).tier == 1
        assert llm.calls == []
        assert (await rt.decide("get rid of the chatbot", SCREEN)).tier == 4

    async def test_off_is_the_v1_routing(self, services: Services) -> None:
        services.settings.voice_intent_model = False
        llm = FakeLLM(calls(("close_panel", {"panel": "chat"})))
        d = await runtime_for(services, llm, mode="off").decide("get rid of the chatbot", SCREEN)
        assert (d.kind, d.tier) == ("chat", 3) and llm.calls == []


class TestAudio:
    AUDIO = wav(b"\x01\x00" * 1600)

    async def test_the_audio_goes_to_the_model_that_hears_and_the_text_to_the_one_that_reads(
        self, services: Services
    ) -> None:
        llm = FakeLLM(calls(("zoom", {"step": "in"})), calls(("zoom", {"step": "in"})))
        rt = runtime_for(services, llm)
        task = rt.start_agent(self.AUDIO, parse_context(SCREEN), rt.session())
        assert task is not None and (await task).decision is not None
        assert (
            llm.calls[0]["role"] == "voice" and llm.audio() == self.AUDIO and "Heard" not in llm.user_text()
        )
        await rt.decide("a little closer", SCREEN)
        assert llm.calls[1]["role"] == "voice_text" and llm.audio() is None and "Heard" in llm.user_text()

    async def test_nothing_starts_on_the_audio_when_it_may_not_or_cannot_be_heard(
        self, services: Services
    ) -> None:
        screen = parse_context(SCREEN)

        def starts(llm: FakeLLM, session: Session | None = None) -> bool:
            rt = runtime_for(services, llm)
            task = rt.start_agent(self.AUDIO, screen, session or rt.session())
            if task is not None:
                task.cancel()
            return task is not None

        assert starts(FakeLLM()) and not starts(FakeLLM(hears=False))
        for setting in ("voice_agent_send_audio", "voice_agent_early"):
            setattr(services.settings, setting, False)
            assert not starts(FakeLLM())
            setattr(services.settings, setting, True)
        session = runtime_for(services, FakeLLM()).session()
        session.drawing.on(SCREEN["active_feeder"]).asks(Pending("Remove TR-1?", undo=1))
        assert not starts(FakeLLM(), session)  # most likely a yes or a no: that needs the transcript

    async def test_an_early_call_that_was_not_applied_is_dropped(self, services: Services) -> None:
        llm = FakeLLM((5.0, calls(("zoom", {"step": "out"}))), calls(("zoom", {"step": "in"})))
        rt = runtime_for(services, llm)
        for said in ("a little closer", "confirm"):
            task = rt.start_agent(self.AUDIO, parse_context(SCREEN), rt.session())
            assert task is not None
            await asyncio.sleep(0)
            d = await rt.decide(said, SCREEN, early=task)
            await asyncio.sleep(0)
            assert task.cancelled()
            assert d.control == "confirm" or d.actions == [{"type": "zoom", "zoom": "in"}]


# --- the stream -----------------------------------------------------------------------------------------------

FINAL = {"type": "final", "utterance_id": "u1", "language": "en", "latency_ms": 300, "avg_logprob": -0.2,
         "no_speech_prob": 0.01}  # fmt: skip


class SpeakingUpstream:
    """Gridwright Voice after stop: speech_end over all the audio received, then the final with ``text``."""

    def __init__(self, text: str, whisper_s: float = 0.0) -> None:
        self.text = text
        self.whisper_s = whisper_s  # how long the transcription takes after speech_end
        self.audio = bytearray()
        self.queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.queue.put_nowait({"type": "ready", "session_id": "s1", "model": "small", "device": "cpu",
                               "language": "en", "sample_rate": 16000})  # fmt: skip

    async def send_json(self, message: dict[str, Any]) -> None:
        if message["type"] == "stop":
            end_ms = len(self.audio) // 32  # 16 kHz PCM16: 32 bytes a millisecond
            span = {"utterance_id": "u1", "start_ms": 0, "end_ms": end_ms}
            await self.queue.put({"type": "speech_end", **span})
            final = {**FINAL, **span, "text": self.text, "audio_ms": end_ms}
            self.task = asyncio.create_task(self._transcribe(final))

    async def _transcribe(self, final: dict[str, Any]) -> None:
        await asyncio.sleep(self.whisper_s)
        await self.queue.put(final)
        await self.queue.put(None)

    async def send_audio(self, data: bytes) -> None:
        self.audio += data

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        while (event := await self.queue.get()) is not None:
            yield event

    async def close(self) -> None:
        pass


@pytest.fixture
def agent_client(
    test_settings: Settings, seeded_store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    test_settings.voice_url = "http://voice.test:8096"
    test_settings.voice_api_key = None
    test_settings.voice_agent = "llm_first"

    async def open_stream(self: GridVoiceClient, start: dict[str, Any]) -> SpeakingUpstream:
        return SpeakingUpstream("show the single line diagram", whisper_s=0.3)

    monkeypatch.setattr(GridVoiceClient, "open_stream", open_stream)
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        yield c


def _wire(client: TestClient, llm: FakeLLM) -> VoiceRuntime:
    services = cast(Any, client.app).state.services
    services.extras["llm"] = llm
    runtime = voice_runtime(services)
    runtime.router.feeders = FeederIndex.build(FEEDERS)
    runtime._loaded_at = time.monotonic() + 3600  # no refresh from the store
    return runtime


class TestAppliedBeforeTheTranscript:
    """GRIDWRIGHT_VOICE_AGENT_EARLY: a view change goes out before Whisper is done; the transcript confirms or corrects."""

    @pytest.fixture
    def slow(self, agent_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Any:
        def says(text: str) -> TestClient:
            async def open_stream(self: GridVoiceClient, start: dict[str, Any]) -> SpeakingUpstream:
                return SpeakingUpstream(text, whisper_s=0.6)

            monkeypatch.setattr(GridVoiceClient, "open_stream", open_stream)
            return agent_client

        return says

    def _events(self, client: TestClient) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        with client.websocket_connect("/api/v1/voice/stream") as ws:
            ws.send_json({"type": "start", "context": SCREEN})
            assert ws.receive_json()["type"] == "ready"
            ws.send_bytes(b"\x07\x00" * 8000)
            ws.send_json({"type": "stop"})
            while not events or events[-1]["type"] != "final":
                events.append(ws.receive_json())
        return events

    def test_a_view_change_does_not_wait_for_whisper(self, slow: Any) -> None:
        client = slow("could I have the one line drawing")
        _wire(client, FakeLLM(calls(("set_view", {"view": "schematic"}))))
        events = self._events(client)
        assert [e["type"] for e in events] == ["speech_end", "agent", "final"]
        early, final = events[1]["decision"], events[2]["decision"]
        assert early["actions"] == [{"type": "set_view", "view": "schematic"}] and not early["applied"]
        assert final["applied"] and final["actions"] == early["actions"]  # shown, not done again
        assert final["text"] == "could I have the one line drawing"

    def test_an_exact_command_takes_a_wrong_answer_back(self, slow: Any) -> None:
        client = slow("zoom in")
        _wire(client, FakeLLM(calls(("zoom", {"step": "out"}))))
        final = self._events(client)[-1]["decision"]
        assert (final["tier"], final["applied"], final["actions"]) == (
            1,
            False,
            [{"type": "zoom", "zoom": "in"}] * 2,  # back in, then in
        )

    def test_the_same_exact_command_is_not_done_twice(self, slow: Any) -> None:
        client = slow("zoom in")
        _wire(client, FakeLLM(calls(("zoom", {"step": "in"}))))
        events = self._events(client)
        assert events[1]["type"] == "agent" and events[-1]["decision"]["applied"]

    def test_only_view_changes_go_early(self, slow: Any) -> None:
        client = slow("could you delete the breaker for me")
        _wire(client, FakeLLM(calls(("plan_network", {"request": "Delete breaker BRK-1"}))))
        events = self._events(client)
        assert [e["type"] for e in events] == ["speech_end", "final"]
        assert events[-1]["decision"]["kind"] == "chat"

    def test_a_control_word_still_counts_after_an_early_answer(self, slow: Any) -> None:
        client = slow("confirm")
        _wire(client, FakeLLM(calls(("zoom", {"step": "fit"}))))
        assert self._events(client)[-1]["decision"]["control"] == "confirm"

    def test_it_can_be_turned_off(self, slow: Any) -> None:
        client = slow("could I have the one line drawing")
        llm = FakeLLM(calls(("set_view", {"view": "schematic"})))
        _wire(client, llm).services.settings.voice_agent_early = False
        events = self._events(client)
        assert [e["type"] for e in events] == ["speech_end", "final"]
        assert not events[-1]["decision"]["applied"] and "Heard" in llm.user_text()


class TestStream:
    AUDIO = b"\x07\x00" * 8000  # half a second

    def _speak(self, client: TestClient, start: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        with client.websocket_connect("/api/v1/voice/stream") as ws:
            ws.send_json({"type": "start", "context": SCREEN, **start})
            assert ws.receive_json()["type"] == "ready"
            ws.send_bytes(self.AUDIO)
            ws.send_json({"type": "stop"})
            speech_end = ws.receive_json()
            while (final := ws.receive_json())["type"] != "final":
                pass  # the agent's early answer
        return speech_end, final

    def test_the_agent_hears_the_clip_from_speech_end(self, agent_client: TestClient) -> None:
        llm = FakeLLM(calls(("set_view", {"view": "schematic"})))
        _wire(agent_client, llm)
        speech_end, final = self._speak(agent_client, {})
        assert speech_end == {
            "type": "speech_end",
            "utterance_id": "u1",
            "start_ms": 0,
            "end_ms": 500,
        }  # relayed
        decision = final["decision"]
        assert (decision["kind"], decision["tier"]) == ("ui", 4)
        assert decision["actions"] == [{"type": "set_view", "view": "schematic"}]
        assert decision["text"] == "show the single line diagram"
        assert len(llm.calls) == 1  # started at speech_end: one call, on the audio
        heard = llm.audio()
        assert heard is not None
        with wave.open(io.BytesIO(heard)) as w:
            assert w.readframes(w.getnframes()) == self.AUDIO

    def test_dictation_sends_nothing_to_the_agent(self, agent_client: TestClient) -> None:
        llm = FakeLLM(calls(("set_view", {"view": "schematic"})))
        _wire(agent_client, llm)
        _, final = self._speak(agent_client, {"mode": "dictate"})
        assert final["decision"]["tier"] in (1, 3) and llm.calls == []
