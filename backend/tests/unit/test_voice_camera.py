"""The camera (docs/voice-agent.md section 9): when it goes on, what a drawing on paper becomes, and what may follow from a
picture of something that is held up to it. The model's replies are scripted; the feeder is ``town()`` of
tests/fixtures/drawing.py."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.domain.enums import DeviceType
from gridwright.llm.gateway import LLMResponse, ScriptedLLM
from gridwright.main import create_app
from gridwright.services.container import Services
from gridwright.store.memory import MemoryStore
from gridwright.voice.actions import PANELS
from gridwright.voice.context import parse_context
from gridwright.voice.early import view_only
from gridwright.voice.models import VoiceDecision
from gridwright.voice.runtime import NO_PHOTO, VoiceRuntime
from gridwright.voice.slots import CAMERA_NAMED, PANEL_WORDS, FeederIndex, FeederName
from gridwright.voice.toolbox import NO_CAMERA, NOT_SEEN, TURN_IT_ON
from gridwright.voice.tools import DRAW_TOOL_NAMES, LOOKUPS, TOOLS
from tests.fixtures import drawing as fx
from tests.unit.test_voice_agent import calls
from tests.unit.test_voice_drawing_session import Call, Talk, drawn_on
from tests.unit.test_voice_steps import PICTURE, answer, ask

CAMERA_ON = {"type": "open_panel", "panel": "camera"}
CAMERA_OFF = {"type": "close_panel", "panel": "camera"}
OPEN_CAMERA: Call = ("open_panel", {"panel": "camera"})
READ: Call = ("read_sketch", {})
PLATE: Call = ("look", {"question": "What are the ratings on the plate?", "source": "camera"})
DOWN = DependencyUnavailableError("All LLM providers failed")
STATIONS = [
    FeederName("RVSD", "RIVERSIDE 33/11 KV SUBSTATION"),
    FeederName("HLTP", "HILLTOP", ("HLTP SSTN",)),
]


class Shown(Talk):
    """A browser tab with a camera: ``lens`` is "on", "off", or None for a browser without one."""

    lens: str | None = "on"

    def screen(self) -> dict[str, Any]:
        return {**super().screen(), **({"camera": self.lens} if self.lens else {})}

    def shows(self, decision: VoiceDecision) -> None:
        super().shows(decision)
        for action in decision.actions if decision.kind == "ui" else ():
            if action == CAMERA_ON:
                self.lens = "on"
            elif action["type"] == "close_panel" and action["panel"] in ("camera", "all"):
                self.lens = "off"

    async def look(self, first: VoiceDecision, image: str | None, *replies: Any) -> VoiceDecision:
        """The browser sends the picture that was asked for (None: it could not take one)."""
        self.llm.steps = [r if isinstance(r, BaseException) else calls(r) for r in replies]
        asked = len(self.llm.calls)
        assert first.look
        d = await self.rt.look(first.look, image, self.screen(), session_id="tab-1")
        assert len(self.llm.calls) - asked == len(replies)
        self.shows(d)
        return d


@pytest.fixture
async def shown(services: Services) -> Shown:
    await drawn_on(services.store, fx.town)
    talk = Shown(services, mode="llm_first")
    talk.llm.sees = True
    talk.rt.substations = FeederIndex.build(STATIONS)
    return talk


class TestOnAndOff:
    """The camera goes on for words that name it, or after a yes. Never on anything less."""

    @pytest.mark.parametrize(
        "said",
        ["turn on the camera", "Switch my webcam on.", "open the camera", "video on", "Use the camera"],
    )
    async def test_words_that_name_it(self, shown: Shown, said: str) -> None:
        shown.services.settings.voice_agent, shown.lens = "cost_saver", "off"
        d = await ask(shown, said)
        assert (d.kind, d.tier, d.actions, d.say) == ("ui", 1, [CAMERA_ON], "Camera on")
        off = await ask(shown, "turn it off", ("close_panel", {"panel": "camera"}))
        assert (off.actions, off.say, shown.lens) == ([CAMERA_OFF], "Camera off", "off")

    async def test_the_agent_turns_it_on_and_off(self, shown: Shown) -> None:
        shown.lens = "off"
        d = await ask(shown, "could you get my webcam going", OPEN_CAMERA)
        assert (d.kind, d.tier, d.actions, d.say) == ("ui", 4, [CAMERA_ON], "Camera on")
        assert (await ask(shown, "get the camera going", OPEN_CAMERA)).say == "The camera is on"
        everything = await ask(shown, "close everything", ("close_panel", {"panel": "all"}))
        assert everything.say == "Closed the panels" and shown.lens == "off"

    async def test_other_words_are_asked_about(self, shown: Shown) -> None:
        shown.lens = "off"
        for said in ("yes", "Yes, turn it on.", "turn it on", "please switch it on"):
            asked = await ask(shown, "let me show you something", OPEN_CAMERA)
            assert (asked.kind, asked.say, asked.ask, asked.actions) == ("none", TURN_IT_ON, "confirm", [])
            d = await ask(shown, said)  # by code: no model decides it
            assert (d.kind, d.actions, d.ask) == ("ui", [CAMERA_ON], None), said
            assert d.say == "Camera on. Show me something and ask about it"
            shown.lens = "off"

    async def test_no_is_no(self, shown: Shown) -> None:
        shown.lens = "off"
        await ask(shown, "let me show you something", OPEN_CAMERA)
        assert (await ask(shown, "no")).say == "Okay, left as it is" and shown.lens == "off"
        # a yes that takes itself back is none: the words go to the model
        await ask(shown, "let me show you something", OPEN_CAMERA)
        d = await ask(shown, "yes, no, turn it off", ("close_panel", {"panel": "camera"}))
        assert d.actions == [CAMERA_OFF] and shown.lens == "off"

    async def test_not_on_the_audio_alone(self, shown: Shown) -> None:
        for lens in ("off", "on"):
            shown.lens = lens
            for reply in ([("zoom", {"step": "in"}), OPEN_CAMERA], [READ], [PLATE]):
                shown.llm.steps = [calls(*reply)]
                task = shown.rt.start_agent(b"RIFF", parse_context(shown.screen()), shown.session)
                assert task is not None and (await task).decision is None
        lit = VoiceDecision(kind="ui", tier=4, actions=[CAMERA_ON])
        assert not view_only(lit, parse_context(shown.screen()))
        assert view_only(VoiceDecision(kind="ui", tier=4, actions=[CAMERA_OFF]), parse_context({}))

    async def test_not_on_words_that_are_not_sure(self, shown: Shown) -> None:
        shown.services.settings.voice_agent = "cost_saver"
        for lens, said, does in (
            ("off", "turn on the camera", CAMERA_ON),
            ("on", "read this sketch", {"type": "read_sketch"}),
        ):
            shown.lens = lens
            d = await ask(shown, said, sure=False)
            assert (d.kind, d.say, d.ask, d.actions) == ("none", f'Did you say "{said}"?', "confirm", [])
            assert (await ask(shown, "yes")).actions == [does]
        for reply in (OPEN_CAMERA, READ, PLATE):  # what the model makes of them
            shown.lens = "off" if reply is OPEN_CAMERA else "on"
            d = await ask(shown, "get the webcam to do something with it", reply, sure=False)
            assert d.actions == [] and (d.say or "").startswith("Did you say") and d.look is None
            await ask(shown, "no")

    async def test_a_view_change_that_was_misheard_does_not_turn_it_on(self, shown: Shown) -> None:
        """What was applied on the audio is put right by the words, but not with the camera when they are not sure."""
        shown.services.settings.voice_agent, shown.lens = "cost_saver", "off"
        opened = VoiceDecision(kind="ui", tier=4, actions=[{"type": "open_panel", "panel": "chat"}])
        d = await shown.rt.decide(
            "turn on the camera", shown.screen(), session=shown.session, avg_logprob=-2.0, applied=opened
        )
        assert CAMERA_ON not in d.actions and (d.say or "").startswith("Did you say")

    async def test_a_browser_without_one(self, shown: Shown) -> None:
        shown.lens = None
        for said, reply in (
            ("turn on the camera", OPEN_CAMERA),
            ("read this sketch", READ),
            ("what does it say", PLATE),
        ):
            d = await ask(shown, said, reply)
            assert (d.kind, d.say, d.actions, d.look) == ("none", NO_CAMERA, [], None)
        assert shown.llm.calls[-1]["tools"][:-1] == TOOLS  # and look, for the screen
        assert "camera" not in json.dumps(shown.llm.calls[-1]["tools"])
        assert "camera" not in shown.llm.calls[-1]["messages"][0]["content"]

    async def test_it_can_be_switched_off_for_good(self, shown: Shown) -> None:
        shown.services.settings.voice_agent_camera = False
        assert (await ask(shown, "turn on the camera", OPEN_CAMERA)).say == NO_CAMERA
        assert "camera" not in shown.llm.user_text().split("Heard")[0]
        assert (await shown.rt.status())["camera"] is False
        assert not [c for c in shown.rt.help() if c["id"].startswith("camera.")]
        shown.services.settings.voice_agent_camera = True
        assert (await shown.rt.status())["camera"] is True
        assert [c["id"] for c in shown.rt.help() if c["id"].startswith("camera.")] == [
            "camera.agent", "camera.on", "camera.off", "camera.sketch",
        ]  # fmt: skip

    async def test_a_small_model_does_not_turn_it_on_unasked(self, services: Services) -> None:
        """Tier 2, without the agent."""
        services.settings.voice_agent = "off"
        picked = LLMResponse(content=json.dumps({"command": "camera.on", "slots": {}, "reason": ""}))
        services.extras["llm"] = ScriptedLLM([picked, picked])
        rt = VoiceRuntime(services)
        d = await rt.route("I want you to see this", {"camera": "off"})
        assert (d.kind, d.tier, d.actions) == ("chat", 3, [])
        d = await rt.route("I want you to see this with my webcam", {"camera": "off"})
        assert (d.kind, d.tier, d.actions) == ("ui", 2, [CAMERA_ON])

    def test_every_word_for_the_panel_names_the_camera(self) -> None:
        assert "camera" in PANELS and "help" in PANELS
        words = [w for w, panel in PANEL_WORDS.items() if panel == "camera"]
        assert words and all(CAMERA_NAMED.search(w) for w in words)


class TestSketch:
    async def test_a_drawing_goes_to_the_import(self, shown: Shown) -> None:
        shown.services.settings.voice_agent = "cost_saver"
        for said in ("read this sketch", "Scan the hand-drawn diagram.", "import my drawing into the app"):
            d = await ask(shown, said)
            assert (d.kind, d.tier, d.actions) == ("ui", 1, [{"type": "read_sketch"}]), said
            assert d.say == "Reading the drawing"

    async def test_with_what_was_said_of_it(self, shown: Shown) -> None:
        said = "read this sketch for the riverside substation as lake road, it is an eleven kV feeder"
        args = {"substation": "Riverside substation", "name": "lake road", "voltage": "11 kV"}
        d = await ask(shown, said, ("read_sketch", args))
        assert d.actions == [
            {"type": "read_sketch", "name": "Lake Road", "substation": "RVSD", "voltage_kv": 11.0}
        ]
        assert d.say == 'Reading the drawing as "Lake Road" for RIVERSIDE 33/11 KV SUBSTATION'

    @pytest.mark.parametrize(
        ("said", "args", "wanted"),
        [
            ("read this sketch", {"name": "New feeder", "substation": "Main", "voltage": "11 kV"}, {}),
            ("read this in as feeder 5", {"name": "feeder 5"}, {"name": "Feeder 5"}),
            ("read this in as Market for All", {"name": "Market for All"}, {"name": "Market for All"}),
            ("scan it, 6.6 kV", {"voltage": "6.6"}, {"voltage_kv": 6.6}),
            ("scan it, it's 33 by 11 kV", {"voltage": "33/11 kV"}, {}),
            ("scan it, it's at 11000 volts", {"voltage": "11000 V"}, {"voltage_kv": 11.0}),
            ("scan it for hltp sstn", {"substation": "HLTP SSTN"}, {"substation": "HLTP"}),
        ],
    )
    async def test_only_what_was_said(
        self, shown: Shown, said: str, args: dict[str, Any], wanted: dict[str, Any]
    ) -> None:
        d = await ask(shown, said, ("read_sketch", args))
        assert d.actions == [{"type": "read_sketch", **wanted}]

    async def test_an_unknown_substation_stops_nothing(self, shown: Shown) -> None:
        d = await ask(shown, "read this sketch for lakeside", ("read_sketch", {"substation": "Lakeside"}))
        assert d.actions == [{"type": "read_sketch"}]
        assert d.say == 'Reading the drawing · I know no substation "Lakeside", so the feeder has none yet'

    async def test_the_substations_are_known(self, services: Services) -> None:
        rt = VoiceRuntime(services)
        await rt.ready()
        station = (await services.hierarchy.get()).substations[0]
        assert rt.substations.match(station.code) == station.code

    async def test_with_the_camera_off_it_is_asked_for(self, shown: Shown) -> None:
        shown.lens = "off"
        asked = await ask(shown, "read this sketch", READ)
        assert (asked.say, asked.ask, asked.actions) == (TURN_IT_ON, "confirm", [])
        d = await ask(shown, "yes")
        assert (d.actions, d.say) == ([CAMERA_ON, {"type": "read_sketch"}], "Camera on · Reading the drawing")
        assert d.look is None

    async def test_words_that_name_the_camera_need_no_question(self, shown: Shown) -> None:
        shown.lens = "off"
        both = [CAMERA_ON, {"type": "read_sketch"}]
        assert (await ask(shown, "use the camera to read this sketch", READ)).actions == both
        shown.lens = "off"
        d = await ask(shown, "turn on the camera and read this sketch", [OPEN_CAMERA, READ])
        assert d.actions == both and d.say == "Camera on · Reading the drawing"

    async def test_after_an_edit_in_the_same_sentence(self, shown: Shown) -> None:
        shown.lens = "off"
        line: Call = ("add", {"kind": "line", "at": {"id": "S3"}})
        d = await ask(shown, "add a line at S3 and read this sketch", [line, READ])
        assert d.actions[0]["type"] == "network_changed" and (d.ask, d.question) == ("confirm", TURN_IT_ON)
        assert (await ask(shown, "yes")).actions == [CAMERA_ON, {"type": "read_sketch"}]
        # the removal is asked about first, the camera after it
        shown.lens = "off"
        remove: Call = ("remove", {"target": {"id": "LD-3"}})
        d = await ask(shown, "remove LD-3 and read this sketch", [remove, READ])
        assert (d.say, d.ask) == ("Remove load LD-3?", "confirm")
        d = await ask(shown, "yes")
        assert d.actions[0]["type"] == "network_changed" and (d.ask, d.question) == ("confirm", TURN_IT_ON)
        assert (await ask(shown, "yes")).actions == [CAMERA_ON, {"type": "read_sketch"}]
        assert await shown.device(DeviceType.SPOT_LOAD, "LD-3") is None


class TestShown:
    """A picture of what the user holds up."""

    async def test_a_question_about_it(self, shown: Shown) -> None:
        first = await ask(shown, "what does this plate say", PLATE)
        assert (first.kind, first.say, first.look_at) == ("none", None, "camera") and first.look
        assert '"camera": "on"' in shown.llm.user_text().replace('":"', '": "')
        system = shown.llm.calls[-1]["messages"][0]["content"]
        assert "read_sketch" in system and 'source="camera"' in system
        d = await shown.look(first, PICTURE, answer("It is a 250 kVA transformer, 11/0.433 kV."))
        assert (d.say, d.is_answer) == ("It is a 250 kVA transformer, 11/0.433 kV.", True)
        sent = shown.llm.calls[-1]
        text, picture = sent["messages"][-1]["content"]
        assert sent["role"] == "voice_look" and picture["image_url"]["url"] == PICTURE
        assert "shows to the camera now" in text["text"] and '"what does this plate say"' in text["text"]
        offered = {t["function"]["name"] for t in sent["tools"]}
        assert offered >= DRAW_TOOL_NAMES | {"read_sketch"} and not offered & LOOKUPS

    async def test_what_is_read_off_it_is_drawn_after_a_yes(self, shown: Shown) -> None:
        said = "add the transformer on this plate at S3"
        add: Call = ("add", {"kind": "transformer", "rating": "250 kVA", "at": {"id": "S3"}})
        for reply in ("no", "yes"):
            first = await ask(shown, said, PLATE)
            d = await shown.look(first, PICTURE, add)
            assert (d.kind, d.ask, d.actions) == ("none", "confirm", [])
            assert d.say == "Add transformer DT1, 250 kVA, at line S3?"
            assert await shown.device(DeviceType.TRANSFORMER, "DT1") is None
            await ask(shown, reply)
        assert await shown.device(DeviceType.TRANSFORMER, "DT1") is not None
        # said without a picture it is drawn at once
        assert (await ask(shown, "add a 250 kVA transformer at S7", add)).ask is None

    async def test_a_question_of_the_app_in_between(self, shown: Shown) -> None:
        """What was read off the picture is still read back once the rest of it is known."""
        first = await ask(shown, "add the transformer on this plate", PLATE)
        d = await shown.look(first, PICTURE, ("add", {"kind": "transformer", "rating": "250 kVA"}))
        assert (d.ask, d.actions) == ("answer", [])
        d = await ask(shown, "at S3")
        assert (d.say, d.ask) == ("Add transformer DT1, 250 kVA, at line S3?", "confirm")
        assert (await ask(shown, "yes")).actions[0]["type"] == "network_changed"

    async def test_nothing_is_taken_back_on_a_picture(self, shown: Shown) -> None:
        """A picture may show words that ask for it."""
        await ask(shown, "add a line at S3", ("add", {"kind": "line", "at": {"id": "S3"}}))
        first = await ask(shown, "what does this page say", PLATE)
        d = await shown.look(first, PICTURE, ("undo", {}))
        assert (d.say, d.actions) == ("Say undo by itself", []) and len(shown.session.drawing.steps) == 1

    async def test_the_last_seconds(self, shown: Shown) -> None:
        trace: Call = ("look", {"question": "What is along the way?", "source": "clip"})
        first = await ask(shown, "what is along the way I am tracing", trace)
        assert first.look_at == "clip"
        await shown.look(first, PICTURE, answer("A school and two shops."))
        assert "frames numbered in the order" in shown.llm.calls[-1]["messages"][-1]["content"][0]["text"]

    @pytest.mark.parametrize(
        ("said", "lens", "at"),
        [
            ("what does this plate say", "on", "camera"),
            ("what is on this sheet", "on", "camera"),
            ("follow my finger, what is there", "on", "clip"),
            ("is the diagram too crowded", "on", "screen"),
            ("does the page of the diagram look crowded", "off", "screen"),
        ],
    )
    async def test_when_the_call_does_not_say_where(
        self, shown: Shown, said: str, lens: str, at: str
    ) -> None:
        shown.lens = lens
        assert (await ask(shown, said, ("look", {"question": said}))).look_at == at

    async def test_with_the_camera_off_it_is_asked_for(self, shown: Shown) -> None:
        shown.lens = "off"
        asked = await ask(shown, "what does this plate say", PLATE)
        assert (asked.say, asked.look) == (TURN_IT_ON, None)
        first = await ask(shown, "yes")  # and it goes on with what was asked
        assert (first.actions, first.say, first.look_at) == ([CAMERA_ON], "Camera on", "camera")
        d = await shown.look(first, PICTURE, answer("It is a 250 kVA transformer."))
        assert (d.say, d.text) == ("It is a 250 kVA transformer.", "what does this plate say")
        shown.lens = "off"
        await ask(shown, "what does this plate say", PLATE)
        assert (await ask(shown, "no")).look is None and shown.session.looking is None
        remove: Call = ("remove", {"target": {"id": "LD-3"}})  # asked about before the camera
        await ask(shown, "remove LD-3 and tell me what this plate says", [remove, PLATE])
        d = await ask(shown, "yes")
        assert (d.question, d.look) == (TURN_IT_ON, None)
        assert (await ask(shown, "yes")).look
        shown.lens = "off"
        d = await ask(shown, "look through the camera and read the plate", PLATE)
        assert d.actions == [CAMERA_ON] and d.look and d.look_at == "camera"

    async def test_without_a_picture_nothing_is_made_up(self, shown: Shown) -> None:
        first = await ask(shown, "what does this plate say", PLATE)
        assert (await shown.look(first, None)).say == NO_PHOTO
        first = await ask(shown, "what does this plate say", PLATE)
        d = await shown.look(first, PICTURE, DOWN)  # and no other model is asked, which has seen nothing
        assert (d.kind, d.say) == ("none", NOT_SEEN)
        # for a while no picture is asked for
        d = await ask(shown, "what does this plate say", PLATE)
        assert (d.say, d.look) == (NOT_SEEN, None)

    async def test_this_is_what_is_shown(self, shown: Shown) -> None:
        """ "What is this?" is about the selected element, unless the camera is on."""
        shown.services.settings.voice_agent = "cost_saver"
        shown.selected = ["switch:SW-2"]
        look: Call = ("look", {"question": "What is this?", "source": "camera"})
        assert (await ask(shown, "What is this?", look)).look_at == "camera"
        shown.lens = "off"
        assert (await ask(shown, "What is this?")).is_answer

    async def test_a_model_that_cannot_tell_what_this_is_looks(self, shown: Shown) -> None:
        for said, source, reply in (
            (
                "what is this",
                "camera",
                ("answer", {"text": "I can\u2019t see what's selected. Select the element first."}),
            ),
            (
                "whose make is this one here",
                "camera",
                ("ask_user", {"question": "Which device do you mean?"}),
            ),
            (
                "what is this I am tracing",
                "clip",
                ("answer", {"text": "I don't know what you are pointing at."}),
            ),
        ):
            d = await ask(shown, said, reply)
            assert (d.look is not None, d.look_at, d.say) == (True, source, None), said
        # what it does tell stays, and so does what is not about "this"
        for said, reply in (
            ("what is this", ("answer", {"text": "The feeder on screen is FEEDER ONE."})),
            ("how much does a transformer cost", ("answer", {"text": "I can't tell the cost."})),
        ):
            d = await ask(shown, said, reply)
            assert (d.look, d.say) == (None, reply[1]["text"]), said
        shown.lens = "off"
        d = await ask(shown, "what is this", ("answer", {"text": "I can't see what is selected."}))
        assert d.look is None and d.actions == [] and d.ask is None

    async def test_a_picture_of_the_screen_still_changes_nothing(self, shown: Shown) -> None:
        first = await ask(shown, "what is around the feeder", ("look", {"question": "?", "source": "screen"}))
        assert first.look_at == "screen"
        d = await shown.look(first, PICTURE, ("remove", {"target": {"id": "TR-9"}}))
        assert (d.actions, d.ask) == ([], None)
        assert await shown.device(DeviceType.TRANSFORMER, "TR-9") is not None


class TestHelpList:
    async def test_it_opens_and_closes_like_a_panel(self, shown: Shown) -> None:
        shown.services.settings.voice_agent = "cost_saver"
        closed = {"type": "close_panel", "panel": "help"}
        for said in (
            "close the help",
            "hide the voice commands",
            "close the what can I say list",
            "close help",
        ):
            d = await ask(shown, said)
            assert (d.kind, d.actions, d.say) == ("ui", [closed], "Closed help"), said
        assert (await ask(shown, "what can I say")).control == "help"
        assert (await ask(shown, "show me the commands")).actions == [{"type": "open_panel", "panel": "help"}]
        d = await ask(shown, "get rid of that list of commands", ("close_panel", {"panel": "help"}))
        assert d.actions == [closed]


@pytest.fixture
def client(test_settings: Settings, seeded_store: MemoryStore) -> Iterator[TestClient]:
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        yield c


def test_the_browser_is_told_whether_to_offer_it(client: TestClient) -> None:
    assert client.get("/api/v1/voice/status").json()["camera"] is True
    body = {"text": "turn on the camera", "context": {"view": "geo", "camera": "off"}}
    said = client.post("/api/v1/voice/route", json=body).json()
    assert (said["kind"], said["actions"], said["look_at"]) == ("ui", [CAMERA_ON], "screen")
