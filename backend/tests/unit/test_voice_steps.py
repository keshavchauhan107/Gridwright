"""Questions, and requests that depend on what is there (docs/voice-agent.md sections 4 and 11): the model looks something up
or asks for a picture of the screen, gets the result and decides again. Its replies are scripted; the feeder is ``town()`` of
tests/fixtures/drawing.py."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.domain.enums import DeviceType, SwitchState
from gridwright.llm.gateway import LLMResponse
from gridwright.main import create_app
from gridwright.services.container import Services
from gridwright.store.memory import MemoryStore
from gridwright.voice.context import parse_context
from gridwright.voice.drawing import state as state_module
from gridwright.voice.models import VoiceDecision
from gridwright.voice.runtime import CANNOT_SEE, NOT_ON_SIGHT
from gridwright.voice.toolbox import NO_PICTURE
from gridwright.voice.tools import LOOKUPS
from tests.fixtures import drawing as fx
from tests.unit.test_voice_agent import calls
from tests.unit.test_voice_drawing_session import CODE, Call, Talk, drawn_on

PICTURE = "data:image/jpeg;base64,/9j/4AAQSkZJRg=="
TRANSFORMERS: Call = ("find", {"target": {"kind": "transformer", "all": True}})
LOADS: Call = ("find", {"target": {"kind": "load", "all": True}})
DOWN = DependencyUnavailableError("All LLM providers failed")
ALL_FOUR = "4 transformers: School road 630 kVA, Market 250 kVA, TR-10 100 kVA and TR-9 100 kVA"


def answer(text: str) -> Call:
    return "answer", {"text": text}


@pytest.fixture
async def talk(services: Services) -> Talk:
    await drawn_on(services.store, fx.town)
    talk = Talk(services, mode="llm_first")
    talk.llm.sees = True
    return talk


async def ask(talk: Talk, said: str, *replies: Any, sure: bool = True) -> VoiceDecision:
    """One utterance and the model's replies to it: each one call, a list of calls, words, or an error."""

    def reply(r: Any) -> Any:
        if isinstance(r, str):
            return LLMResponse(content=r)
        return r if isinstance(r, BaseException) else calls(*([r] if isinstance(r, tuple) else r))

    talk.llm.steps, asked = [reply(r) for r in replies], len(talk.llm.calls)
    d = await talk.rt.decide(said, talk.screen(), session=talk.session, avg_logprob=-0.2 if sure else -2.0)
    assert len(talk.llm.calls) - asked == len(replies), f"the model was asked otherwise about {said!r}"
    talk.shows(d)
    return d


def result(talk: Talk) -> dict[str, Any]:
    """What the model was last told of a lookup."""
    message = [m for m in talk.llm.calls[-1]["messages"] if m["role"] == "tool"][-1]
    return dict(json.loads(message["content"]))


class TestLookups:
    async def test_a_request_that_depends_on_what_is_there(self, talk: Talk) -> None:
        d = await ask(
            talk, "zoom to the biggest transformer", TRANSFORMERS, ("zoom_to", {"target": {"id": "TR-7"}})
        )
        assert (d.kind, d.is_answer) == ("ui", False)
        assert d.actions == [{"type": "zoom_to_element", "id": "transformer:TR-7"}]
        first, second = talk.llm.calls
        assert [c["role"] for c in (first, second)] == ["voice_text", "voice_text"]
        # the same question, the model's own call, and what it found
        asked = second["messages"][2]
        assert second["messages"][:2] == first["messages"] and len(second["messages"]) == 4
        assert asked["role"] == "assistant" and asked["tool_calls"][0]["function"]["name"] == "find"
        assert second["messages"][3]["tool_call_id"] == asked["tool_calls"][0]["id"]
        found = result(talk)
        assert found["found"] == 4 and found["of_size"]["100 kVA"] == 2 and found["together"] == "1,080 kVA"

    async def test_a_question_is_answered_from_the_facts(self, talk: Talk) -> None:
        said = "There are 4 transformers, two of them 100 kVA."
        d = await ask(talk, "how many transformers are there", TRANSFORMERS, answer(said))
        assert (d.kind, d.say, d.is_answer, d.actions) == ("none", said, True, [])
        in_words = await ask(talk, "how many are there", TRANSFORMERS, said)  # not as a tool call
        assert (in_words.say, in_words.is_answer) == (said, True)
        assert '"did": "There are 4 transformers' in talk.llm.user_text()  # for "and how big are they?"

    async def test_on_the_map_too(self, talk: Talk) -> None:
        talk.camera = {"center": [77.20528, 28.5985], "zoom": 15.5}
        d = await ask(talk, "how many transformers are there", TRANSFORMERS, answer("There are 4."))
        assert '"center":[77.20528,28.5985]' in talk.llm.user_text() and d.say == "There are 4."
        assert (await ask(talk, "how close is this", answer("Zoom level 15.5."))).say == "Zoom level 15.5."

    async def test_a_figure_that_was_not_found_is_never_said(self, talk: Talk) -> None:
        d = await ask(talk, "how many transformers are there", TRANSFORMERS, answer("There are 6 of them."))
        assert (d.say, d.is_answer) == (ALL_FOUR, True)

    async def test_a_figure_out_of_nowhere_is_looked_up(self, talk: Talk) -> None:
        guess, right = answer("There are 5 transformers."), answer("There are 4 transformers.")
        d = await ask(talk, "how many transformers are there", guess, TRANSFORMERS, right)
        assert d.say == "There are 4 transformers."
        note = talk.llm.calls[1]["messages"][1]["content"][-1]["text"]
        assert "There are 5 transformers." in note and "find" in note
        # it insists, or has no second answer: the planner's question, as it was asked
        for again in (guess, DOWN):
            d = await ask(talk, "how many transformers are there", guess, again)
            assert (d.kind, d.chat_text, d.say) == ("chat", "how many transformers are there", None)

    async def test_what_the_model_was_given_needs_no_lookup(self, talk: Talk) -> None:
        talk.selected = ["transformer:TR-8"]
        d = await ask(talk, "how big is it", answer("It is 250 kVA."))
        assert d.say == "It is 250 kVA."
        assert 'Selected: {"id": "TR-8", "name": "Market", "kind": "transformer", "size": "250 kVA"' in (
            talk.llm.user_text()
        )

    async def test_what_was_found_is_told_when_the_model_says_nothing_of_it(self, talk: Talk) -> None:
        for silence in (DOWN, TimeoutError(), "", TRANSFORMERS):  # the last one asks the same again
            d = await ask(talk, "how many transformers are there", TRANSFORMERS, silence)
            assert (d.kind, d.say, d.is_answer) == ("none", ALL_FOUR, True)
        nothing = ("find", {"target": {"kind": "recloser", "all": True}})
        d = await ask(talk, "where are the reclosers", nothing, DOWN)
        assert d.say == "There is no recloser on this feeder"
        assert (await ask(talk, "what is on this feeder", ("find", {}), DOWN)).say == (
            "FEEDER ONE has 6 lines, 4 transformers, 4 loads, 3 busbars, 2 switches, 1 breaker, 1 fuse and 1 PV system, "
            "2,040 m of line in all. Open: SW-2"
        )

    async def test_the_last_reply_cannot_look_anything_up(self, talk: Talk) -> None:
        d = await ask(
            talk, "which is bigger, the largest load or the smallest transformer", TRANSFORMERS, LOADS, ""
        )
        offered = [{t["function"]["name"] for t in c["tools"]} for c in talk.llm.calls]
        assert LOOKUPS <= offered[0] == offered[1] and not LOOKUPS & offered[2]
        assert d.say == f"{ALL_FOUR}. 4 loads: LD-1 300 kVA, LD-2 120 kVA, LD-4 60 kVA and LD-3 40 kVA"
        talk.services.settings.voice_agent_max_steps = 1
        talk.rt._agent = None
        assert (await ask(talk, "how many transformers are there", TRANSFORMERS)).say == ALL_FOUR

    async def test_the_rest_of_the_reply_waits_for_the_facts(self, talk: Talk) -> None:
        """It was decided without them."""
        guess, meant = ("select", {"target": {"id": "TR-9"}}), ("select", {"target": {"id": "TR-7"}})
        d = await ask(
            talk, "zoom in and select the biggest one", [("zoom", {"step": "in"}), TRANSFORMERS, guess], meant
        )
        assert d.actions == [
            {"type": "zoom", "zoom": "in"},
            {"type": "select_elements", "ids": ["transformer:TR-7"]},
        ]
        told = talk.llm.calls[-1]["messages"][2:]
        assert [c["function"]["name"] for c in told[0]["tool_calls"]] == ["zoom", "find"]
        assert json.loads(told[1]["content"]) == {"done": "Zoomed in"}

    async def test_a_view_change_said_again_is_done_once(self, talk: Talk) -> None:
        zoom = ("zoom", {"step": "in"})
        d = await ask(
            talk, "zoom in, how many loads are there", [zoom, LOADS], [zoom, answer("There are 4 loads.")]
        )
        assert d.actions == [{"type": "zoom", "zoom": "in"}] and d.say == "There are 4 loads."

    async def test_nothing_is_looked_up_on_the_audio_alone(self, talk: Talk) -> None:
        zoom, guess = ("zoom", {"step": "in"}), ("select", {"target": {"id": "TR-9"}})
        talk.llm.steps = [calls(zoom, TRANSFORMERS, guess)]
        task = talk.rt.start_agent(b"RIFF", parse_context(talk.screen()), talk.session)
        assert task is not None
        heard = await task
        assert heard.decision is not None and heard.decision.actions == [{"type": "zoom", "zoom": "in"}]
        assert len(talk.llm.calls) == 1
        # it was applied; the words ask for more than that
        talk.llm.steps = [calls(zoom, TRANSFORMERS), calls(answer("There are 4."))]
        d = await talk.rt.decide(
            "zoom in and tell me how many transformers there are",
            talk.screen(),
            session=talk.session,
            applied=heard.decision,
        )
        assert d.applied and d.is_answer and d.say == "There are 4."

    async def test_it_is_what_the_answer_named(self, talk: Talk, monkeypatch: pytest.MonkeyPatch) -> None:
        talk.selected = ["breaker:BRK-1"]
        biggest = answer("The biggest is School road (TR-7), 630 kVA.")
        await ask(talk, "which transformer is the biggest", TRANSFORMERS, biggest)
        there = await ask(talk, "get closer to it", ("zoom_to", {"target": {"which": "selected"}}))
        assert there.actions == [{"type": "zoom_to_element", "id": "transformer:TR-7"}]
        # much later "it" is the element that is selected on the screen
        talk.selected = ["breaker:BRK-1"]
        await ask(talk, "which transformer is the biggest", TRANSFORMERS, biggest)
        now = state_module._clock()
        monkeypatch.setattr(state_module, "_clock", lambda: now + 60)
        there = await ask(talk, "get closer to it", ("zoom_to", {"target": {"which": "selected"}}))
        assert there.actions == [{"type": "zoom_to_element", "id": "breaker:BRK-1"}]


class TestEdits:
    async def test_equipment_is_drawn_where_the_facts_say(self, talk: Talk) -> None:
        """ "The biggest transformer" is found; that nobody said "TR 7" is no reason to put it elsewhere."""
        load = ("add", {"kind": "load", "rating": "40 kVA", "at": {"id": "TR-7"}})
        d = await ask(talk, "add a 40 kVA load at the biggest transformer", TRANSFORMERS, load)
        assert (d.kind, d.say) == ("ui", "Added load LD5, 40 kVA, at School road")
        assert (await talk.say("undo")).say == "Undone: added load LD5, 40 kVA, at School road"

    async def test_a_removal_is_read_back_all_the_same(self, talk: Talk) -> None:
        d = await ask(talk, "remove the smallest load", LOADS, ("remove", {"target": {"id": "LD-3"}}))
        assert (d.ask, d.say) == ("confirm", "Remove load LD-3?")
        await talk.say("yes")
        assert await talk.device(DeviceType.SPOT_LOAD, "LD-3") is None

    async def test_a_condition(self, talk: Talk) -> None:
        breaker = ("find", {"target": {"kind": "breaker"}})
        turn = ("set_state", {"target": {"kind": "breaker"}, "state": "open"})
        d = await ask(talk, "if the breaker is closed, open it", breaker, turn)
        assert d.say == "Open breaker BRK-1 (3 loads lose supply)?"
        await talk.say("yes")
        d = await ask(
            talk, "if the breaker is closed, open it", breaker, answer("The breaker is open already.")
        )
        assert (d.kind, d.say) == ("none", "The breaker is open already.")
        device = await talk.device(DeviceType.BREAKER, "BRK-1")
        assert device is not None and device.state is SwitchState.OPEN

    async def test_nothing_is_drawn_twice(self, talk: Talk) -> None:
        line = ("add", {"kind": "line", "at": {"id": "S3"}})
        again = ("add", {"kind": "line", "at": {"kind": "line", "id": "S3"}})
        lines: Call = ("find", {"target": {"kind": "line", "all": True}})
        said = answer("There are 7 lines now.")
        d = await ask(talk, "add a line at S3 and tell me how many there are", [line, lines], [again, said])
        assert result(talk)["found"] == 7  # with the one that was just drawn
        assert len(d.actions) == 1 and (d.say or "").endswith("There are 7 lines now.")
        assert sum(d.type is DeviceType.OVERHEAD_LINE for d in (await talk.net()).devices) == 7

    async def test_the_apps_question_is_answered_by_a_lookup(self, talk: Talk) -> None:
        small = ("select", {"target": {"kind": "transformer", "rating_kva": 100}})
        asked = await ask(
            talk, "select the 100 kVA transformer and zoom in", [small, ("zoom", {"step": "in"})]
        )
        assert asked.say == "Which one: TR-10 or TR-9?"
        without = ("select", {"target": {"id": "TR-10"}})
        d = await ask(talk, "the one that has no supply", TRANSFORMERS, without)
        assert d.actions == [
            {"type": "select_elements", "ids": ["transformer:TR-10"]},
            {"type": "zoom", "zoom": "in"},  # what was said after the call that lacked something
        ]
        assert d.ask is None and not talk.session.drawing.asking

    async def test_words_that_are_not_sure_change_nothing(self, talk: Talk) -> None:
        remove = ("remove", {"target": {"id": "LD-3"}})
        d = await ask(talk, "remove the smallest load", LOADS, remove, sure=False)
        assert d.say == 'Did you say "remove the smallest load"?' and d.actions == []


class TestWhatIsThis:
    async def test_it_needs_no_model_when_requests_are_saved(self, talk: Talk) -> None:
        talk.services.settings.voice_agent = "cost_saver"
        talk.selected = ["switch:SW-2"]
        d = await ask(talk, "What's this?")
        assert (d.say, d.is_answer) == (
            "Switch SW-2, 400 A, 11 kV, open. Fed by line S3, feeds line S7",
            True,
        )
        talk.selected = []
        nothing = answer("You are looking at the map of FEEDER ONE.")
        assert (await ask(talk, "What's this?", nothing)).say == "You are looking at the map of FEEDER ONE."

    async def test_it_is_answered_when_the_model_is_not(self, talk: Talk) -> None:
        talk.selected = ["pv:PV-1"]
        d = await ask(talk, "what is this", DOWN)
        assert d.say == "PV system PV-1, 50 kW, 0.4 kV. Fed by transformer TR-9"
        assert (await ask(talk, "what is this worth", DOWN)).kind == "chat"


class TestLook:
    LOOK: Call = ("look", {"question": "What is around the feeder?"})
    AROUND = "The feeder runs along a road with houses on both sides."

    async def look(self, talk: Talk, look: str | None, image: str | None, *replies: Any) -> VoiceDecision:
        """The browser sends the picture (None: it could not take one)."""
        talk.llm.steps = [r if isinstance(r, BaseException | LLMResponse) else calls(r) for r in replies]
        asked = len(talk.llm.calls)
        d = await talk.rt.look(look or "?", image, talk.screen(), session_id="tab-1")
        assert len(talk.llm.calls) - asked == len(replies)
        return d

    async def test_the_model_sees_the_screen_when_it_asks_to(self, talk: Talk) -> None:
        first = await ask(talk, "what is around this feeder", self.LOOK)
        assert (first.kind, first.say, first.is_answer) == ("none", None, False) and first.look
        assert talk.session.memory.prompt() == []  # it is not decided yet
        d = await self.look(talk, first.look, PICTURE, answer(self.AROUND))
        assert (d.kind, d.say, d.is_answer, d.look) == ("none", self.AROUND, True, None)
        assert d.text == "what is around this feeder"
        sent = talk.llm.calls[-1]
        assert sent["role"] == "voice_look" and not LOOKUPS & {t["function"]["name"] for t in sent["tools"]}
        assert [m["role"] for m in sent["messages"]] == ["system", "user", "assistant", "tool", "user"]
        text, picture = sent["messages"][-1]["content"]
        assert picture == {"type": "image_url", "image_url": {"url": PICTURE}}
        assert (
            "the diagram as the user sees it" in text["text"] and "What is around the feeder?" in text["text"]
        )
        assert "highlighted" not in text["text"]  # nothing is selected
        assert talk.session.memory.prompt() == [{"heard": d.text, "did": self.AROUND}]
        # it is asked for once, and an old picture is nothing to decide on
        assert (await self.look(talk, first.look, PICTURE)).say is None

    async def test_what_else_was_said_is_done_first(self, talk: Talk) -> None:
        geo = ("set_view", {"view": "geo"})
        first = await ask(talk, "show the map and tell me what is around", [geo, self.LOOK])
        assert first.look and first.kind == "ui" and first.actions == [{"type": "set_view", "view": "geo"}]
        both = await ask(talk, "which is the biggest one and what is around it", TRANSFORMERS, self.LOOK)
        d = await self.look(talk, both.look, PICTURE, answer(self.AROUND))
        assert d.say == self.AROUND
        roles = [m["role"] for m in talk.llm.calls[-1]["messages"]]
        assert roles == ["system", "user", "assistant", "tool", "assistant", "tool", "user"]

    async def test_without_a_picture_it_answers_from_what_it_knows(self, talk: Talk) -> None:
        cannot = answer("I cannot see the map now. The feeder has 4 transformers.")
        first = await ask(talk, "what is around this feeder", self.LOOK)
        d = await self.look(talk, first.look, None, cannot)
        assert d.say == "I cannot see the map now. The feeder has 4 transformers."
        assert talk.llm.calls[-1]["role"] == "voice_text"
        assert result(talk) == NO_PICTURE
        # no model can read it: the same, and for a while no picture is asked for
        first = await ask(talk, "what is around this feeder", self.LOOK)
        d = await self.look(talk, first.look, PICTURE, DOWN, answer("I cannot see the map now."))
        assert d.say == "I cannot see the map now."
        blind = await ask(talk, "what is around this feeder", self.LOOK, answer("I cannot see the map now."))
        assert (blind.look, blind.say) == (None, "I cannot see the map now.")

    async def test_no_answer_at_all(self, talk: Talk) -> None:
        first = await ask(talk, "what is around this feeder", self.LOOK)
        d = await self.look(talk, first.look, PICTURE, DOWN, TimeoutError())
        assert (d.kind, d.say) == ("none", CANNOT_SEE)

    async def test_something_else_said_in_between_drops_it(self, talk: Talk) -> None:
        first = await ask(talk, "what is around this feeder", self.LOOK)
        await ask(talk, "uh")  # not a word of it
        assert talk.session.looking is not None
        await ask(talk, "get closer", ("zoom", {"step": "in"}))
        d = await self.look(talk, first.look, PICTURE)
        assert (d.kind, d.say, d.actions) == ("none", None, [])

    async def test_nothing_is_changed_on_a_picture(self, talk: Talk) -> None:
        """What is written in a picture is no request."""
        first = await ask(talk, "what is around this feeder", self.LOOK)
        d = await self.look(talk, first.look, PICTURE, ("remove", {"target": {"id": "TR-9"}}))
        assert (d.kind, d.say, d.ask, d.actions) == ("none", NOT_ON_SIGHT, None, [])
        assert await talk.device(DeviceType.TRANSFORMER, "TR-9") is not None
        first = await ask(talk, "what is around this feeder", self.LOOK)
        d = await self.look(talk, first.look, PICTURE, ("select", {"target": {"id": "TR-9"}}))
        assert d.actions == [{"type": "select_elements", "ids": ["transformer:TR-9"]}]

    async def test_what_is_selected_is_highlighted_in_it(self, talk: Talk) -> None:
        talk.selected = ["transformer:TR-9"]
        first = await ask(talk, "what is next to it", self.LOOK)
        await self.look(talk, first.look, PICTURE, answer("A school."))
        assert "with what is selected highlighted" in talk.llm.calls[-1]["messages"][-1]["content"][0]["text"]

    async def test_an_open_question_stays_open(self, talk: Talk) -> None:
        first = await ask(talk, "what is around this feeder", self.LOOK)
        asked = await ask(talk, "delete the smallest load", LOADS, ("remove", {"target": {"id": "LD-3"}}))
        assert asked.ask == "confirm"
        late = await self.look(talk, first.look, PICTURE)  # the browser may see this one last
        assert (late.kind, late.say, late.ask, late.question) == ("none", None, "confirm", asked.question)

    async def test_it_is_only_offered_when_there_is_a_model_for_it(self, talk: Talk) -> None:
        def offered() -> bool:
            sent = talk.llm.calls[-1]
            named = "look" in {t["function"]["name"] for t in sent["tools"]}
            assert named is ("look(question)" in sent["messages"][0]["content"])
            return named

        zoom = ("zoom", {"step": "in"})
        await ask(talk, "get closer", zoom)
        assert offered()
        talk.llm.sees = False
        await ask(talk, "get closer", zoom)
        assert not offered()
        talk.llm.sees, talk.services.settings.voice_agent_look = None, False
        await ask(talk, "get closer", zoom)
        assert not offered()


@pytest.fixture
def client(test_settings: Settings, seeded_store: MemoryStore) -> Iterator[TestClient]:
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        yield c


def test_the_browser_sends_the_picture(client: TestClient) -> None:
    body = {"look": "gone", "image": PICTURE, "context": {"active_feeder": CODE}, "session_id": "tab-1"}
    said = client.post("/api/v1/voice/look", json=body)
    assert said.status_code == 200 and (said.json()["kind"], said.json()["say"]) == ("none", None)
    assert client.post("/api/v1/voice/look", json={"look": "gone"}).status_code == 200  # none could be taken
    for image in ("https://example.org/a.jpg", "data:text/html;base64,PGI+", "data:image/jpeg;base64,"):
        assert client.post("/api/v1/voice/look", json={**body, "image": image}).status_code == 422
