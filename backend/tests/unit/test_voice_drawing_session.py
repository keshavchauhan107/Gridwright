"""Conversations of somebody drawing by voice (docs/voice-agent.md section 8), through the runtime and the store: what is
applied at once, what is read back first and what a yes, a no or an "undo" then does, what an unsure transcript may not
do, and what the browser is told. The model's tool calls are scripted."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterator
from typing import Any, ClassVar, cast

import pytest
from fastapi.testclient import TestClient

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.domain.enums import DeviceType, SwitchState
from gridwright.domain.network import Device, FeederNetwork
from gridwright.main import create_app
from gridwright.services.container import Services
from gridwright.services.gridwright_voice_client import GridVoiceClient
from gridwright.sld.render import bar_directions
from gridwright.store.base import CommandRecord
from gridwright.store.memory import MemoryStore
from gridwright.voice.context import parse_context
from gridwright.voice.drawing import edits as edits_module
from gridwright.voice.drawing.answers import said_no, said_yes, turned_down
from gridwright.voice.early import view_only
from gridwright.voice.models import VoiceDecision
from gridwright.voice.runtime import VoiceRuntime, voice_runtime
from gridwright.voice.slots import FeederIndex
from tests.fixtures import drawing as fx
from tests.unit.test_voice_agent import FakeLLM, SpeakingUpstream, calls
from tests.unit.test_voice_router import FEEDERS

CODE = "RVSD-11KV-000001"
OTHER = "HLTW_11KV_000310"
Call = tuple[str, dict[str, Any]]

LINE_AT_S3: Call = ("add", {"kind": "line", "at": {"id": "S3"}})
DELETE_TR7: Call = ("remove", {"target": {"id": "TR-7"}})
RESIZE_TR7: Call = ("change", {"target": {"id": "TR-7"}, "property": "rating", "value": "250 kVA"})


class Talk:
    """A browser tab: what is said, with the calls the model would make, and what the tab then shows."""

    def __init__(self, services: Services, *, mode: str = "cost_saver") -> None:
        services.settings.voice_agent = cast(Any, mode)
        self.services = services
        self.llm = FakeLLM()
        services.extras["llm"] = self.llm
        self.rt = VoiceRuntime(services)
        self.rt.router.feeders = FeederIndex.build(FEEDERS)
        self.rt._loaded_at = time.monotonic() + 3600  # the index above, not the store's
        self.session = self.rt.session("tab-1", "thread-1")
        self.feeder: str | None = CODE
        self.selected: list[str] = []
        self.camera: dict[str, Any] | None = None  # set: the map is on screen, not the diagram

    def screen(self) -> dict[str, Any]:
        items = [dict(zip(("type", "id"), ref.split(":", 1), strict=True)) for ref in self.selected]
        shown = {"view": "geo", "map": self.camera} if self.camera else {"view": "schematic"}
        return {**shown, "active_feeder": self.feeder, "selection": items}

    async def say(self, said: str, *wanted: Call, sure: bool = True) -> VoiceDecision:
        """One utterance; without calls the model must not be asked."""
        self.llm.steps, asked = [calls(*wanted)] if wanted else [], len(self.llm.calls)
        d = await self.rt.decide(
            said, self.screen(), session=self.session, avg_logprob=-0.2 if sure else -2.0
        )
        assert len(self.llm.calls) - asked == bool(wanted), f"the model was asked about {said!r}"
        self.shows(d)
        return d

    def shows(self, decision: VoiceDecision) -> None:
        """What the browser reports as selected after a decision: the one device it was told of. A line is outlined in the
        diagram, but is no selection it reports."""
        for a in decision.actions if decision.kind in ("ui", "chat") else ():
            if a["type"] == "focus_feeder":
                self.feeder, self.selected = a["feeder"], []
                continue
            shown = a.get("ids", [a["id"]] if "id" in a else None)
            if shown is not None:
                self.selected = shown if len(shown) == 1 and not shown[0].startswith("section:") else []

    async def net(self, feeder: str = CODE) -> FeederNetwork:
        return await self.services.networks.get(feeder)

    async def device(self, dtype: DeviceType, name: str) -> Device | None:
        return next(
            (d for d in (await self.net()).devices if d.type is dtype and d.id.rsplit(":", 1)[-1] == name),
            None,
        )

    async def records(self) -> list[tuple[str, str]]:
        """The history, oldest first."""
        return [(r.actor, r.summary) for r in reversed(await self.services.networks.history(CODE))]


async def drawn_on(store: Any, feeder: Callable[[str], FeederNetwork] = fx.feeder) -> None:
    """The seeded workspace with a feeder of tests/fixtures/drawing.py, twice (the small one the second time), and its
    equipment."""
    await store.save_equipment(fx.library())
    await store.save_network(feeder(CODE))
    first = next(f for f in (await store.hierarchy()).feeders if f.code == CODE)
    await store.save_entity(first.model_copy(update={"code": OTHER, "name": "HILLTOP 310"}))
    await store.save_network(fx.feeder(OTHER))


@pytest.fixture
async def drawing(services: Services) -> Services:
    await drawn_on(services.store)
    return services


def network_changed(*ids: str, feeder: str = CODE) -> dict[str, Any]:
    return {"type": "network_changed", "feeder": feeder, "ids": list(ids)}


class TestDrawing:
    async def test_the_owners_sequence(self, drawing: Services) -> None:
        """A transformer, a vertical busbar, two lines, two transformers; change one, go to it, open it; undo it all."""
        await drawing.store.save_network(fx.empty(CODE))
        before = await drawing.networks.get(CODE)
        talk = Talk(drawing)
        first = await talk.say(
            "add a 250 kVA transformer", ("add", {"kind": "transformer", "rating": "250 kVA"})
        )
        assert (first.kind, first.tier, first.ask) == ("ui", 4, None)
        assert first.actions == [network_changed(f"transformer:{CODE}:DT1")]
        assert first.say == "Added transformer DT1, 250 kVA, at the start of the feeder"

        await talk.say("draw a vertical busbar", ("add", {"kind": "busbar", "orientation": "vertical"}))
        assert drawing.sld is not None
        view = await drawing.sld.get(CODE)
        assert list(bar_directions(view.diagram).values()) == ["vertical"]

        lines = await talk.say("then two lines", ("add", {"kind": "line", "count": 2}))
        assert len(lines.actions[0]["ids"]) == 2 and talk.selected == []

        asked = await talk.say("then two transformers", ("add", {"kind": "transformer", "count": 2}))
        assert (asked.kind, asked.ask, asked.actions) == ("none", "confirm", [])
        assert asked.say == (
            "The library has no transformer for 0.4 kV, only for 11 kV. "
            "Add 2 transformers, 250 kVA each: DT2 at line S2 and DT3 at line S3 anyway?"
        )
        done = await talk.say("yes")  # behind a transformer: low voltage, so it was read back
        assert done.actions[0]["ids"] == [f"transformer:{CODE}:DT2", f"transformer:{CODE}:DT3"]

        second = {"kind": "transformer", "ordinal": 2}
        change = await talk.say(
            "make the second one 100 kVA",
            ("change", {"target": second, "property": "rating", "value": "100 kVA"}),
        )
        assert change.say == "Changed transformer DT3 from 250 kVA to 100 kVA" and change.ask is None
        there = await talk.say("zoom to it")
        assert there.actions == [{"type": "zoom_to_element", "id": f"transformer:{CODE}:DT3"}]
        shown = await talk.say("open its properties", ("show_properties", {"target": {"which": "selected"}}))
        assert shown.actions == [{"type": "open_properties", "id": f"transformer:{CODE}:DT3"}]

        records = await talk.records()
        assert [actor for actor, _ in records] == ["voice"] * 5
        assert records[1][1] == "Voice: added BUS 1 at transformer DT1"

        for left in range(4, -1, -1):  # step by step, without a model
            undone = await talk.say("undo")
            assert (undone.kind, undone.actions[0]["type"]) == ("ui", "network_changed")
            assert (undone.say or "").startswith("Undone: ") and len(talk.session.drawing.steps) == left
        after = await drawing.networks.get(CODE)
        assert (after.nodes, after.sections, after.devices) == (before.nodes, before.sections, before.devices)

    async def test_what_was_drawn_can_be_found_at_once(self, drawing: Services) -> None:
        talk = Talk(drawing)
        everything = ("select", {"target": {"kind": "line", "all": True}})
        assert len((await talk.say("select all lines of the feeder", everything)).actions[0]["ids"]) == 3
        await talk.say("add a line at S3", LINE_AT_S3)
        assert len((await talk.say("select all lines of the feeder", everything)).actions[0]["ids"]) == 4
        # by somebody else, too
        await drawing.networks.apply(CODE, [{"op": "remove_section", "id": f"{CODE}:S5"}])
        assert len((await talk.say("select all lines of the feeder", everything)).actions[0]["ids"]) == 3

    async def test_view_changes_and_edits_in_one_sentence_keep_their_order(self, drawing: Services) -> None:
        talk = Talk(drawing)
        d = await talk.say(
            "zoom in, add a line at S3 and go to it",
            ("zoom", {"step": "in"}),
            LINE_AT_S3,
            ("zoom_to", {"target": {"which": "selected"}}),
        )
        new = f"section:{CODE}:S5"
        assert d.actions == [
            {"type": "zoom", "zoom": "in"},
            network_changed(new),
            {"type": "zoom_to_element", "id": new},
        ]
        assert (
            d.say == "Zoomed in · Added line S5, 290 m, from line S3 (the usual length here) · Zoomed to S5"
        )

    async def test_an_edit_and_a_study_in_one_sentence(self, drawing: Services) -> None:
        talk = Talk(drawing)
        d = await talk.say(
            "add a line at S3 and run a load flow",
            LINE_AT_S3,
            ("plan_network", {"request": "Run a load flow"}),
        )
        assert (d.kind, d.chat_text, d.actions[0]["type"]) == ("chat", "Run a load flow", "network_changed")
        assert len((await talk.net()).sections) == 5  # stored before the chat starts on it

    async def test_without_a_feeder_on_screen(self, drawing: Services) -> None:
        talk = Talk(drawing)
        talk.feeder = None
        d = await talk.say("add a line", ("add", {"kind": "line"}))
        assert (d.kind, d.say) == ("none", "Open a feeder first, then I can draw on it")
        assert (await talk.say("undo", ("undo", {}))).say == "Open a feeder first"
        talk.feeder = "NOWHERE"
        assert (await talk.say("add a line", ("add", {"kind": "line"}))).say == "I could not load this feeder"


class TestIt:
    """What "it" means: the selection the browser reports, else what was pointed at by voice, else what was drawn last."""

    IT: ClassVar[dict[str, Any]] = {"which": "selected"}

    async def test_pointed_at_then_drawn_then_clicked(self, drawing: Services) -> None:
        talk = Talk(drawing)
        load: Call = ("add", {"kind": "load", "rating": "20 kVA", "at": {"id": "S3"}})
        await talk.say("add a 20 kVA load at S3", load)
        await talk.say("go to line S2", ("zoom_to", {"target": {"id": "S2"}}))
        assert talk.selected == []
        change: Call = ("change", {"target": self.IT, "property": "length", "value": "100 metres"})
        d = await talk.say("make it 100 metres long", change)
        assert d.question == "Change the length of line S2 from 220 m to 100 m?"
        assert (await talk.say("zoom to it")).actions == [{"type": "zoom_to_element", "id": "section:S2"}]
        last: Call = ("remove", {"target": {"which": "last_added"}})
        assert (await talk.say("remove the last one I added", last)).question == "Remove load LD2?"
        await talk.say("clear the selection")
        assert (await talk.say("zoom to it")).actions[0]["id"] == f"spot_load:{CODE}:LD2"
        talk.selected = ["transformer:TR-7"]  # clicked
        assert (await talk.say("zoom to it")).actions[0]["id"] == "transformer:TR-7"

    async def test_drawing_goes_on_from_what_was_pointed_at(self, drawing: Services) -> None:
        talk = Talk(drawing)
        await talk.say("add a line at S3", LINE_AT_S3)
        await talk.say("select line S1", ("select", {"target": {"id": "S1"}}))
        d = await talk.say("then a 20 kVA load", ("add", {"kind": "load", "rating": "20 kVA"}))
        assert d.say == "Added load LD2, 20 kVA, at line S1"

    async def test_on_a_feeder_opened_in_the_same_sentence(self, drawing: Services) -> None:
        talk = Talk(drawing)
        there: Call = ("zoom_to", {"target": {"kind": "breaker"}})
        await talk.say(
            "open hilltop 310 and go to its breaker", ("show_feeder", {"feeder": "hilltop 310"}), there
        )
        talk.selected = []  # not reported yet
        d = await talk.say("open it", ("set_state", {"target": self.IT, "state": "open"}))
        assert d.question == "Open breaker BRK-1 (1 load loses supply)?"

    async def test_the_selection_from_before_an_edit_is_not_it(self, drawing: Services) -> None:
        """The browser reports it for a moment longer."""
        talk = Talk(drawing)
        talk.selected = ["transformer:TR-7"]
        await talk.say("add a line at S3", LINE_AT_S3)
        talk.selected = ["transformer:TR-7"]
        assert (await talk.say("zoom to it")).actions[0]["id"] == f"section:{CODE}:S5"


async def test_a_doubled_pair_of_quotes_is_taken_off(drawing: Services) -> None:
    d = await Talk(drawing).say(
        "open the breaker", ("set_state", {"target": {"id": "BRK-1"}, "state": '"open"'})
    )
    assert (d.ask, d.say) == ("confirm", "Open breaker BRK-1 (1 load loses supply)?")


async def test_two_select_calls_select_both(drawing: Services) -> None:
    d = await Talk(drawing).say(
        "mark the breaker and the fuse",
        ("select", {"target": {"kind": "breaker"}}),
        ("select", {"target": {"kind": "fuse"}}),
    )
    assert d.actions == [{"type": "select_elements", "ids": ["breaker:BRK-1", "fuse:FU-9"]}]
    assert d.say == "Selected 2 elements"


class TestReadBack:
    """Equipment that was there before is changed only after a yes."""

    async def test_yes_and_no(self, drawing: Services) -> None:
        talk = Talk(drawing)
        asked = await talk.say("change the rating of TR 7 to 250 kVA", RESIZE_TR7)
        assert (asked.kind, asked.ask, asked.actions) == ("none", "confirm", [])
        assert asked.say == "Change School road from 630 kVA to 250 kVA?"
        assert await talk.records() == []
        left = await talk.say("no, leave it")
        assert (left.say, left.ask, left.question) == ("Okay, left as it is", None, None)
        assert (await talk.say("yes")).control == "confirm"  # nothing is open any more: the chat's approvals
        assert await talk.records() == []

        await talk.say("change the rating of TR 7 to 250 kVA", RESIZE_TR7)
        done = await talk.say("Yes, please.")
        assert (done.kind, done.actions) == ("ui", [network_changed("transformer:TR-7")])
        assert done.say == "Changed School road from 630 kVA to 250 kVA" and done.text == "Yes, please."
        assert await talk.records() == [("voice", "Voice: changed School road from 630 kVA to 250 kVA")]
        transformer = await talk.device(DeviceType.TRANSFORMER, "TR-7")
        assert transformer is not None and transformer.equipment_id == "3P_11/0.4KV_250KVA"

    async def test_a_look_at_it_first_keeps_the_question_open(self, drawing: Services) -> None:
        talk = Talk(drawing)
        await talk.say("delete TR 7", DELETE_TR7)
        zoomed = await talk.say("zoom in")
        assert (zoomed.tier, zoomed.say) == (1, "Zooming in")
        assert (zoomed.ask, zoomed.question) == ("confirm", "Remove School road with load LD-1?")
        look = await talk.say("show me its load", ("show_properties", {"target": {"kind": "load"}}))
        assert look.actions == [{"type": "open_properties", "id": "spot_load:LD-1"}]
        assert (await talk.say("okay, do it")).say == "Removed School road with load LD-1"
        assert await talk.device(DeviceType.TRANSFORMER, "TR-7") is None

    async def test_only_a_plain_yes_counts(self, drawing: Services) -> None:
        talk = Talk(drawing)
        await talk.say("delete TR 7", DELETE_TR7)
        assert (await talk.say("yes?", ("nothing", {}))).kind == "none"
        unsure = await talk.say("yes", sure=False)  # perhaps only a cough
        assert unsure.ask == "confirm" and (unsure.say or "").startswith("Remove School road")
        assert await talk.records() == [] and talk.session.drawing.pending is not None
        await talk.say("no, not that one", ("nothing", {}))
        assert (await talk.say("yes")).control == "confirm" and await talk.records() == []

    async def test_something_else_in_between_drops_it(self, drawing: Services) -> None:
        for other in ("add a line at S3", "run a load flow", "cancel", "stop listening"):
            talk = Talk(drawing)
            await talk.say("delete TR 7", DELETE_TR7)
            await talk.say(other, *([LINE_AT_S3] if "line" in other else []))
            assert (await talk.say("yes")).control == "confirm", other
        assert await talk.device(DeviceType.TRANSFORMER, "TR-7") is not None

    async def test_what_was_said_before_the_edit_is_done_at_once(self, drawing: Services) -> None:
        talk = Talk(drawing)
        d = await talk.say(
            "go to TR 7, delete it and fit the view",
            ("zoom_to", {"target": {"id": "TR-7"}}),
            ("remove", {"target": {"which": "selected"}}),
            ("zoom", {"step": "fit"}),
        )
        assert (d.kind, d.ask) == ("ui", "confirm")
        assert d.actions == [{"type": "zoom_to_element", "id": "transformer:TR-7"}]
        assert d.say == "Zoomed to School road · Remove School road with load LD-1?"
        done = await talk.say("yes")
        assert done.actions == [network_changed(), {"type": "zoom", "zoom": "fit"}]

    async def test_a_yes_too_late(self, drawing: Services) -> None:
        """Somebody else changed the feeder while the question was open."""
        talk = Talk(drawing)
        await talk.say("delete TR 7", DELETE_TR7)
        await drawing.networks.apply(
            CODE, [{"op": "remove_section", "id": "S4"}, {"op": "remove_section", "id": "S2"}]
        )
        d = await talk.say("yes")
        assert d.say == "The feeder has changed meanwhile. Say it again"
        assert d.failed and d.actions == [network_changed()]  # the browser loads it as it is now
        assert len(await talk.records()) == 1 and talk.session.drawing.steps == []

    async def test_on_a_feeder_opened_in_the_same_sentence(self, drawing: Services) -> None:
        talk = Talk(drawing)
        await talk.say(
            "open hilltop 310 and open its breaker",
            ("show_feeder", {"feeder": "hilltop 310"}),
            ("set_state", {"target": {"kind": "breaker"}, "state": "open"}),
        )
        assert talk.feeder == OTHER  # the browser opened it; the question is about it
        done = await talk.say("yes")
        assert done.actions == [network_changed("breaker:BRK-1", feeder=OTHER)]
        breaker = next(d for d in (await talk.net(OTHER)).devices if d.type is DeviceType.BREAKER)
        assert breaker.state is SwitchState.OPEN and await talk.records() == []

    async def test_the_setting(self, drawing: Services) -> None:
        drawing.settings.voice_agent_confirm_changes = False
        talk = Talk(drawing)
        assert (await talk.say("change the rating of TR 7 to 250 kVA", RESIZE_TR7)).ask is None
        assert (await talk.say("delete TR 7", DELETE_TR7)).ask == "confirm"  # a misheard word deletes nothing


class TestQuestions:
    async def test_what_came_before_a_question_is_done_and_the_rest_goes_on_after_the_answer(
        self, drawing: Services
    ) -> None:
        talk = Talk(drawing)
        d = await talk.say(
            "add a line at S3, then a load and a busbar",
            LINE_AT_S3,
            ("add", {"kind": "load"}),
            ("add", {"kind": "busbar"}),
        )
        assert (d.kind, d.ask, d.actions) == ("ui", "answer", [network_changed(f"section:{CODE}:S5")])
        assert (d.say or "").endswith(" · How many kVA is the load?") and len(await talk.records()) == 1
        again = await talk.say("yes")  # that is no answer, and no approval of anything else
        assert (again.kind, again.say, again.ask) == ("none", "How many kVA is the load?", "answer")
        done = await talk.say("seventy five")
        assert done.say == "Added load LD2, 75 kVA, at line S5 · Added BUS 1 at load LD2"
        assert not talk.session.drawing.asking and len(await talk.records()) == 2

    async def test_a_longer_answer_goes_to_the_model_with_the_question(self, drawing: Services) -> None:
        talk = Talk(drawing)
        await talk.say(
            "add a load at S3 and a line", ("add", {"kind": "load", "at": {"id": "S3"}}), LINE_AT_S3
        )
        completed: Call = ("add", {"kind": "load", "at": {"id": "S3"}, "rating": "75 kVA"})
        d = await talk.say("I would say it is about seventy five or so", completed)
        assert '"app_asked": "How many kVA is the load?"' in talk.llm.user_text()
        assert '"about": {"tool": "add", "kind": "load", "at": {"id": "S3"}}' in talk.llm.user_text()
        assert (d.say or "").startswith("Added load LD2, 75 kVA, at line S3 · Added line S")  # with the rest
        assert not talk.session.drawing.asking

    async def test_no_model_no_chat(self, drawing: Services) -> None:
        """The answer to the app's question means nothing to the chat: it is asked again."""
        talk = Talk(drawing)
        await talk.say("add a load at S3", ("add", {"kind": "load", "at": {"id": "S3"}}))
        talk.llm.steps = [DependencyUnavailableError("All LLM providers failed")]
        d = await talk.rt.decide("well about the same as the other one", talk.screen(), session=talk.session)
        assert (d.kind, d.say, d.ask) == ("none", "How many kVA is the load?", "answer")

    async def test_a_yes_with_a_question_after_it(self, drawing: Services) -> None:
        talk = Talk(drawing)
        first = await talk.say("open the breaker and add a load at S3",
                               ("set_state", {"target": {"kind": "breaker"}, "state": "open"}),
                               ("add", {"kind": "load", "at": {"id": "S3"}}))  # fmt: skip
        assert first.say == "Open breaker BRK-1 (1 load loses supply)?" and first.ask == "confirm"
        done = await talk.say("yes")
        assert done.say == "Opened breaker BRK-1 (1 load loses supply) · How many kVA is the load?"
        assert done.ask == "answer"
        assert (await talk.say("20 kVA")).say == "Added load LD2, 20 kVA, at line S3"


class TestUnsureWords:
    """Nothing is changed on a transcript the recogniser was not sure of."""

    async def test_an_edit_is_asked_about_first(self, drawing: Services) -> None:
        talk = Talk(drawing)
        d = await talk.say("add a line at S3", LINE_AT_S3, sure=False)
        assert (d.kind, d.low_confidence, d.ask) == ("none", True, "confirm")
        assert d.say == 'Did you say "add a line at S3"?' and await talk.records() == []
        assert (await talk.say("no")).say == "Okay. Say it again"
        await talk.say("add a line at S3", LINE_AT_S3, sure=False)
        done = await talk.say("yes", LINE_AT_S3)  # now the model may carry it out
        assert done.actions == [network_changed(f"section:{CODE}:S5")] and len(await talk.records()) == 1

    async def test_it_is_about_the_next_words_only(self, drawing: Services) -> None:
        talk = Talk(drawing)
        await talk.say("add a line at S3", LINE_AT_S3, sure=False)
        await talk.say("zoom in")
        assert (await talk.say("yes")).control == "confirm" and await talk.records() == []

    async def test_undo_studies_and_views(self, drawing: Services) -> None:
        talk = Talk(drawing)
        await talk.say("add a line at S3", LINE_AT_S3)
        undo = await talk.say("undo", sure=False)
        assert undo.say == 'Did you say "undo"?' and len(await talk.records()) == 1
        assert (await talk.say("yes")).say == "Undone: added line S5, 290 m, from line S3"
        study = await talk.say("run a load flow", sure=False)
        assert (study.kind, study.ask, study.say) == ("none", "confirm", 'Did you say "run a load flow"?')
        assert (await talk.say("yes")).chat_text == f"Run a load flow on feeder {CODE}"
        assert (await talk.say("zoom in", sure=False)).kind == "ui"  # harmless: done

    async def test_the_audio_alone_changes_nothing(self, drawing: Services) -> None:
        talk = Talk(drawing)
        talk.llm.steps = [calls(("zoom", {"step": "in"}), LINE_AT_S3)]
        agent = talk.rt.agent()
        assert agent is not None
        task = talk.rt.start_agent(b"RIFF", parse_context(talk.screen()), talk.session)
        assert task is not None
        outcome = await task
        assert outcome.decision is None and outcome.waits and await talk.records() == []


class TestUndo:
    async def test_somebody_elses_change_is_read_back(self, drawing: Services) -> None:
        talk = Talk(drawing)
        await talk.say("add a line at S3", LINE_AT_S3)
        rename = {"op": "update_device", "type": "fuse", "id": "FU-9", "label": "Main fuse"}
        await drawing.networks.apply(CODE, [rename], summary="Renamed the fuse")
        asked = await talk.say("undo")
        assert asked.say == 'The last change was not made by voice: "Renamed the fuse". Undo it?'
        assert (asked.kind, asked.ask) == ("none", "confirm")
        assert (await talk.say("no")).say == "Okay, left as it is"
        await talk.say("undo")
        assert (await talk.say("yes")).say == "Undone: Renamed the fuse"
        fuse = await talk.device(DeviceType.FUSE, "FU-9")
        assert fuse is not None and fuse.label is None
        assert (
            await talk.say("undo")
        ).say == "Undone: added line S5, 290 m, from line S3"  # now the own one is last
        assert (await talk.say("undo")).say == "There is nothing to undo on this feeder"

    async def test_it_changed_again_before_the_yes(self, drawing: Services) -> None:
        talk = Talk(drawing)
        for name in ("One", "Two"):
            rename = {"op": "update_device", "type": "fuse", "id": "FU-9", "label": name}
            await drawing.networks.apply(CODE, [rename], summary=name)
            if name == "One":
                await talk.say("undo")
        assert (await talk.say("yes")).say == "The feeder has changed meanwhile. Say undo again"
        fuse = await talk.device(DeviceType.FUSE, "FU-9")
        assert fuse is not None and fuse.label == "Two"

    async def test_undo_with_a_question_open_drops_the_question(self, drawing: Services) -> None:
        talk = Talk(drawing)
        await talk.say("add a line at S3", LINE_AT_S3)
        await talk.say("delete TR 7", DELETE_TR7)
        assert (await talk.say("undo")).say == "Dropped. Say undo again to take back the last change"
        assert len(await talk.records()) == 1
        assert (await talk.say("undo")).say == "Undone: added line S5, 290 m, from line S3"

    async def test_what_comes_back_is_shown(self, drawing: Services) -> None:
        talk = Talk(drawing)
        await talk.say("add a line at S3", LINE_AT_S3)
        go: Call = ("zoom_to", {"target": {"which": "selected"}})
        both, one = ["transformer:TR-7", "spot_load:LD-1"], ["transformer:TR-7"]
        for edit, back, asked in ((DELETE_TR7, both, [go]), (RESIZE_TR7, one, [])):
            await talk.say("the school road transformer", edit)
            await talk.say("yes")
            assert (await talk.say("undo")).actions == [network_changed(*back)]
            there = await talk.say("zoom to it", *asked)
            assert there.actions == [{"type": "zoom_to_element", "id": "transformer:TR-7"}]
        more = {"target": {"id": "LD-1"}, "property": "rating", "value": "350 kVA"}
        await talk.say("increase the load LD 1 to 350 kVA", ("change", more))
        await talk.say("yes")
        assert (await talk.say("undo")).actions == [network_changed("spot_load:LD-1")]
        assert (await talk.say("undo")).actions == [network_changed()]  # the line is gone, nothing came back

    async def test_several_steps_as_far_as_they_were_drawn_here(self, drawing: Services) -> None:
        talk = Talk(drawing)
        rename = {"op": "update_device", "type": "fuse", "id": "FU-9", "label": "Main fuse"}
        await drawing.networks.apply(CODE, [rename], summary="Renamed the fuse")
        await talk.say("add a line at S3", LINE_AT_S3)
        await talk.say("then a 20 kVA load", ("add", {"kind": "load", "rating": "20 kVA"}))
        d = await talk.say("undo the last three steps", ("undo", {"steps": 3}))
        assert d.say == (
            "Undone: added load LD2, 20 kVA, at line S5; added line S5, 290 m, from line S3 · "
            "The change before that was not drawn here"
        )
        assert len((await talk.net()).sections) == 4

    async def test_a_busbar_turned_and_turned_back(self, drawing: Services) -> None:
        assert drawing.sld is not None
        talk = Talk(drawing)
        await talk.say("draw a busbar at S3", ("add", {"kind": "busbar", "at": {"id": "S3"}}))

        async def drawn() -> Any:
            assert drawing.sld is not None
            return bar_directions((await drawing.sld.get(CODE)).diagram).get(f"{CODE}:N5")

        assert await drawn() == "horizontal"
        turn = {"target": {"which": "selected"}, "property": "orientation", "value": "vertical"}
        d = await talk.say("make it vertical", ("change", turn))
        assert d.say == "Turned BUS 1 vertical" and await drawn() == "vertical"
        assert len(await talk.records()) == 1  # a matter of the drawing, not of the network
        assert (
            await talk.say("undo")
        ).say == "Undone: turned BUS 1 vertical" and await drawn() == "horizontal"
        assert (await talk.say("undo")).say == "Undone: added BUS 1 at line S3" and await drawn() is None

    async def test_a_step_taken_back_elsewhere_is_no_step_any_more(self, drawing: Services) -> None:
        talk = Talk(drawing)
        await talk.say("add a line at S3", LINE_AT_S3)
        await talk.say("then a 20 kVA load", ("add", {"kind": "load", "rating": "20 kVA"}))
        await drawing.networks.undo(CODE)  # with a button, or by the assistant
        assert (await talk.say("undo")).say == "Undone: added line S5, 290 m, from line S3"
        assert (await talk.say("undo")).say == "There is nothing to undo on this feeder"

    async def test_the_creation_of_the_feeder(self, drawing: Services) -> None:
        built = CommandRecord(
            id=0, feeder_code=CODE, actor="user", summary="Built", commands=[{"op": "build_feeder"}]
        )
        await drawing.store.append_commands(built)
        talk = Talk(drawing)
        await talk.say("add a line at S3", LINE_AT_S3)
        await talk.say("undo")
        d = await talk.say("undo")
        assert (d.kind, d.say, d.ask) == ("none", "That cannot be undone", None)

    async def test_undo_and_then_something_else(self, drawing: Services) -> None:
        talk = Talk(drawing)
        await talk.say("add a line at S3", LINE_AT_S3)
        d = await talk.say(
            "undo that and add a 20 kVA load at S3",
            ("undo", {}),
            ("add", {"kind": "load", "rating": "20 kVA", "at": {"id": "S3"}}),
        )
        assert [a["type"] for a in d.actions] == ["network_changed", "network_changed"]
        assert d.actions[1]["ids"] == [f"spot_load:{CODE}:LD2"]
        assert [d.id for d in (await talk.net()).devices][-1] == f"{CODE}:LD2"


class TestBeforeTheTranscript:
    async def test_the_rest_of_a_sentence_whose_view_change_was_heard(self, drawing: Services) -> None:
        talk = Talk(drawing)
        zoomed = VoiceDecision(kind="ui", tier=4, actions=[{"type": "zoom", "zoom": "in"}], say="Zoomed in")
        assert view_only(zoomed, parse_context(talk.screen()))
        talk.llm.steps = [calls(("zoom", {"step": "in"}), LINE_AT_S3)]
        d = await talk.rt.decide(
            "zoom in and add a line at S3", talk.screen(), session=talk.session, applied=zoomed
        )
        assert d.actions == [network_changed(f"section:{CODE}:S5")] and not d.applied  # not zoomed twice
        only = await talk.rt.decide(
            "a bit closer please", talk.screen(), session=talk.session, applied=zoomed
        )
        assert only.applied and len(talk.llm.calls) == 1  # nothing more was said


class TestValidation:
    async def test_the_steps_of_a_drawing_are_validated_once_in_the_background(
        self, drawing: Services, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(edits_module, "VALIDATE_AFTER_S", 0.05)
        talk = Talk(drawing)
        await talk.say("add a line at S3", LINE_AT_S3)
        await talk.say("then a 20 kVA load", ("add", {"kind": "load", "rating": "20 kVA"}))
        assert await drawing.rulebook.history(CODE) == []
        await asyncio.wait_for(talk.rt.edits._validations[CODE], 10)
        runs = await drawing.rulebook.history(CODE)
        assert [(r.trigger, r.actor, r.thread_id) for r in runs] == [("edit", "voice", "thread-1")]

    async def test_closing_the_app_does_not_wait_for_it(self, drawing: Services) -> None:
        talk = Talk(drawing)
        await talk.say("add a line at S3", LINE_AT_S3)
        await asyncio.wait_for(talk.rt.aclose(), 1)
        assert talk.rt.edits._validations[CODE].cancelled()


@pytest.mark.parametrize(
    ("said", "question", "answer"),
    [
        ("yes", "Remove DT3?", "yes"),
        ("Yes, please.", "Remove DT3?", "yes"),
        ("okay", "Remove DT3?", "yes"),
        ("um, yeah, do it", "Remove DT3?", "yes"),
        ("that\N{RIGHT SINGLE QUOTATION MARK}s right", "Remove DT3?", "yes"),
        ("yes remove the transformer", "Remove transformer DT3 (2 loads lose supply)?", "yes"),
        ("yes?", "Remove DT3?", None),
        ("yes but not the load", "Remove DT3 with load LD4?", None),
        ("yes the load", "Remove DT3 with load LD4?", None),
        ("yes DT3", "Remove DT3 and DT4?", None),
        ("yes 630", "Change School road from 630 kVA to 1,000 kVA?", None),
        ("yes close it", "Open breaker BRK-1?", None),
        ("yes and add a load", "Remove DT3?", None),
        ("remove it", "Remove DT3?", None),
        ("no", "Remove DT3?", "no"),
        ("no, leave it", "Remove DT3?", "no"),
        ("don't", "Remove DT3?", "no"),
        ("cancel that", "Remove DT3?", "no"),
        ("no the other one", "Remove DT3?", None),
        ("stop listening", "Remove DT3?", None),
        ("", "Remove DT3?", None),
    ],
)
def test_a_plain_yes_and_a_plain_no(said: str, question: str, answer: str | None) -> None:
    assert (said_yes(said, question), said_no(said, question)) == (answer == "yes", answer == "no")


def test_a_no_with_something_after_it() -> None:
    assert turned_down("no, the other one") and turned_down("um no make it 250")
    assert not turned_down("note the breaker") and not turned_down("yes") and not turned_down("")


@pytest.fixture
def client(test_settings: Settings, seeded_store: MemoryStore) -> Iterator[TestClient]:
    test_settings.voice_agent = "cost_saver"
    test_settings.voice_url, test_settings.voice_api_key = "http://voice.test:8096", None
    asyncio.run(drawn_on(seeded_store))
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        yield c


def test_the_help_shows_how_to_draw_and_ask_when_the_agent_is_on(client: TestClient) -> None:
    def commands() -> dict[str, list[str]]:
        listed = client.get("/api/v1/voice/commands").json()["commands"]
        return {c["id"]: c["examples"] for c in listed}

    assert next(iter(commands())) == "view.schematic"  # no LLM is configured
    extras = cast(Any, client.app).state.services.extras
    extras["llm"] = FakeLLM(sees=True)
    first, second = list(commands().items())[:2]
    assert first[0] == "draw.agent" and "then two lines" in first[1]
    assert second[0] == "ask.agent" and "what is around this feeder" in second[1]
    extras["llm"] = FakeLLM(sees=False)  # no model that reads pictures
    assert "what is around this feeder" not in commands()["ask.agent"]


def test_the_route_keeps_a_drawing_per_browser_tab(client: TestClient) -> None:
    services = cast(Any, client.app).state.services
    services.extras["llm"] = FakeLLM(calls(DELETE_TR7))
    voice_runtime(services)
    screen = {"view": "geo", "active_feeder": CODE}

    def route(text: str, session: str) -> dict[str, Any]:
        body = {"text": text, "context": screen, "session_id": session, "thread_id": "t1"}
        return cast(dict[str, Any], client.post("/api/v1/voice/route", json=body).json())

    asked = route("delete TR 7", "tab-1")
    assert (asked["ask"], asked["say"]) == ("confirm", "Remove School road with load LD-1?")
    assert route("yes", "tab-2")["control"] == "confirm"  # another tab was not asked
    done = route("yes", "tab-1")
    assert (done["kind"], done["actions"]) == ("ui", [network_changed()])
    ids = {d["id"] for d in client.get(f"/api/v1/feeders/{CODE}/network").json()["devices"]}
    assert "TR-7" not in ids and "BRK-1" in ids


def test_dictated_words_change_nothing(client: TestClient) -> None:
    services = cast(Any, client.app).state.services
    services.extras["llm"] = llm = FakeLLM(calls(LINE_AT_S3))
    body = {"text": "add a line at S3", "context": {"active_feeder": CODE}, "session_id": "tab-1"}
    before = client.get(f"/api/v1/feeders/{CODE}/network").json()

    typed = client.post("/api/v1/voice/route", json={**body, "mode": "dictate"}).json()

    assert (typed["kind"], typed["tier"], typed["actions"]) == ("chat", 3, [])  # the browser types them
    assert llm.calls == []
    assert client.get(f"/api/v1/feeders/{CODE}/network").json() == before
    assert client.post("/api/v1/voice/route", json={**body, "mode": "shout"}).status_code == 422


class Speaks(SpeakingUpstream):
    """Gridwright Voice for somebody who says several things without waiting ("... / ...")."""

    async def _transcribe(self, final: dict[str, Any]) -> None:
        await asyncio.sleep(self.whisper_s)
        for n, text in enumerate(self.text.split(" / "), 1):
            await self.queue.put({**final, "utterance_id": f"u{n}", "text": text})
        await self.queue.put(None)


class TestStream:
    """Over the microphone: the browser is a moment behind, it still shows what was there before the last decision."""

    @pytest.fixture
    def decided(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Any:
        def says(text: str, *replies: Any, hears: bool = False) -> list[dict[str, Any]]:
            """The decisions of the finals; ``hears``: the first reply is the voice model's, on the audio."""

            async def open_stream(self: GridVoiceClient, start: dict[str, Any]) -> SpeakingUpstream:
                return Speaks(text, whisper_s=0.6 if hears else 0.0)

            monkeypatch.setattr(GridVoiceClient, "open_stream", open_stream)
            services = cast(Any, client.app).state.services
            services.extras["llm"] = FakeLLM(*replies, hears=hears)
            runtime = voice_runtime(services)
            runtime.router.feeders = FeederIndex.build(FEEDERS)
            runtime._loaded_at = time.monotonic() + 3600
            finals: list[dict[str, Any]] = []
            with client.websocket_connect("/api/v1/voice/stream") as ws:
                start = {"type": "start", "session_id": "tab-1", "thread_id": "t1"}
                ws.send_json({**start, "context": {"view": "schematic", "active_feeder": CODE}})
                assert ws.receive_json()["type"] == "ready"
                ws.send_bytes(b"\x07\x00" * 8000)
                ws.send_json({"type": "stop"})
                while len(finals) < text.count(" / ") + 1:
                    if (event := ws.receive_json())["type"] == "final":
                        finals.append(event["decision"])
            return finals

        return says

    def _sections(self, client: TestClient, feeder: str) -> int:
        return len(client.get(f"/api/v1/feeders/{feeder}/network").json()["sections"])

    def test_one_after_the_other(self, client: TestClient, decided: Any) -> None:
        first, second, third = decided(
            "add a line at S3 / then a load / 20 kVA",
            (0.2, calls(LINE_AT_S3)),  # slow: the next words are heard before it is drawn
            calls(("add", {"kind": "load"})),
        )
        assert first["say"] == "Added line S5, 290 m, from line S3 (the usual length here)"
        assert (second["say"], second["ask"]) == ("How many kVA is the load?", "answer")
        assert third["say"] == "Added load LD2, 20 kVA, at line S5"
        # after a pause of the microphone it goes on from there; the drawing belongs to the tab, not to the stream
        assert decided("undo")[0]["say"] == "Undone: added load LD2, 20 kVA, at line S5"
        assert self._sections(client, CODE) == 5

    def test_what_follows_a_feeder_being_opened_is_drawn_on_it(
        self, client: TestClient, decided: Any
    ) -> None:
        opened, drawn = decided("open hilltop 310 / add a line at S3", calls(LINE_AT_S3))
        assert opened["actions"] == [{"type": "focus_feeder", "feeder": OTHER}]
        assert drawn["actions"] == [network_changed(f"section:{OTHER}:S5", feeder=OTHER)]
        assert (self._sections(client, CODE), self._sections(client, OTHER)) == (4, 5)

    def test_an_edit_lands_on_the_feeder_it_was_said_on(self, client: TestClient, decided: Any) -> None:
        """The voice model heard "open hilltop 310", which was done at once; the transcript says something else."""
        misheard = calls(("show_feeder", {"feeder": "hilltop 310"}))
        (d,) = decided("add a line at S3", misheard, calls(LINE_AT_S3), hears=True)
        back = {"type": "focus_feeder", "feeder": CODE}
        assert d["actions"] == [back, network_changed(f"section:{CODE}:S5")]
        assert (self._sections(client, CODE), self._sections(client, OTHER)) == (5, 4)

    def test_so_does_the_question_about_one(self, client: TestClient, decided: Any) -> None:
        misheard = calls(("show_feeder", {"feeder": "hilltop 310"}))
        (d,) = decided("delete TR 7", misheard, calls(DELETE_TR7), hears=True)
        assert (d["kind"], d["ask"]) == ("ui", "confirm")
        assert d["actions"] == [{"type": "focus_feeder", "feeder": CODE}]
        assert decided("yes")[0]["actions"] == [network_changed()]
        assert self._sections(client, CODE) == 3  # the load it fed is gone with its connection
