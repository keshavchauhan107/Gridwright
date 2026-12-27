"""Drawing by voice without a model (docs/voice-agent.md section 8): where new equipment goes, what it is, what is read
back first, what lasts between utterances, and short answers to the app's questions."""

from __future__ import annotations

import time
from typing import Any

import pytest

from gridwright.domain.commands import apply_batch
from gridwright.domain.enums import DeviceLocation, DeviceType, EquipmentType, Phase, SwitchState
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.graph import NetworkGraph
from gridwright.domain.network import Device, FeederNetwork
from gridwright.llm.gateway import ToolCall
from gridwright.voice.context import parse_context
from gridwright.voice.drawing import state as state_module
from gridwright.voice.drawing.amounts import number, quantity
from gridwright.voice.drawing.answers import answer
from gridwright.voice.drawing.draft import MAX_ELEMENTS, Draft
from gridwright.voice.drawing.errors import DrawError, QuestionError
from gridwright.voice.drawing.picker import DEVICE_OF, Picker
from gridwright.voice.drawing.state import DrawState, Pending, Waiting
from gridwright.voice.drawing.wording import as_said, lacks_a_step
from gridwright.voice.normalise import units_written
from gridwright.voice.selectors import Drawn, Target, elements, feeder_wide, resolve
from tests.fixtures import drawing as fx

Call = tuple[str, dict[str, Any]]


class Session:
    """Someone drawing by voice on one feeder: every :meth:`say` is one utterance, carried out at once."""

    def __init__(self, net: FeederNetwork, library: EquipmentLibrary | None = None, **picker: Any) -> None:
        self.net = net
        self.library = library or fx.library()
        self.picker = picker
        self.state = DrawState().on(net.feeder_code)
        self.selected: list[str] = []  # what the browser says is selected
        self.draft: Draft | None = None
        self.records = 0

    def try_(self, heard: str, *calls: Call) -> Draft:
        """The draft of an utterance, not carried out."""
        items = [dict(zip(("type", "id"), r.split(":", 1), strict=True)) for r in self.selected]
        self.screen = parse_context({"active_feeder": self.net.feeder_code, "selection": items})
        picker = Picker(self.library, **self.picker)
        self.draft = Draft(self.net, picker, self.state, self.screen, nominal_kv=11.0)
        for tool, args in calls:
            self.draft.run(tool, dict(args), heard)
        return self.draft

    def say(self, heard: str, *calls: Call) -> Draft:
        draft = self.try_(heard, *calls)
        self.net, _ = apply_batch(self.net, draft.commands)
        assert self.net.reference_errors() == []
        self.records += 1
        self.state.commit(draft, self.records, self.screen)
        if draft.show:
            self.selected = list(draft.show)
        return draft

    def asks(self, heard: str, *calls: Call) -> QuestionError:
        with pytest.raises(QuestionError) as caught:
            self.try_(heard, *calls)
        return caught.value

    def refuses(self, heard: str, *calls: Call) -> str:
        with pytest.raises(DrawError) as caught:
            self.try_(heard, *calls)
        assert not isinstance(caught.value, QuestionError), caught.value.message
        return caught.value.message

    def device(self, dtype: DeviceType, name: str) -> Device:
        return next(d for d in self.net.devices if d.type is dtype and d.id.rsplit(":", 1)[-1] == name)


def add(kind: str, **args: Any) -> Call:
    return "add", {"kind": kind, **args}


def change(target: dict[str, Any], prop: str, value: Any) -> Call:
    return "change", {"target": target, "property": prop, "value": value}


def done(draft: Draft) -> str:
    return " · ".join(op.done for op in draft.ops)


# --- sizes as they are said ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("630 kVA", (630.0, "kVA")),
        ("1 MVA", (1000.0, "kVA")),
        ("1,000 kva", (1000.0, "kVA")),
        ("a hundred amps", (100.0, "A")),
        ("1.5 km", (1500.0, "m")),
        ("half a kilometre", (500.0, "m")),
        ("one and a half km", (1500.0, "m")),
        ("two hundred metres", (200.0, "m")),
        ("300 kVAr", (300.0, "kvar")),
        ("40kW", (40.0, "kW")),
        ("75 kV-a", (75.0, "kVA")),  # as speech recognition writes it
        ("100 kilowatt hours", (100.0, "kWh")),
        ("a hundred kilovolt amps", (100.0, "kVA")),
        (75, (75.0, None)),
        ("75", (75.0, None)),
        ("school road", None),
        ("", None),
        (True, None),
        (float("nan"), None),
    ],
)
def test_quantity(said: Any, expected: Any) -> None:
    assert quantity(said) == expected


@pytest.mark.parametrize(
    ("heard", "written"),
    [
        ("Add a 100 kV-a-transformer at S3.", "Add a 100 kVA transformer at S3."),
        ("I need a 75 kV-a transformer.", "I need a 75 kVA transformer."),
        ("A 300 kV-ar capacitor", "A 300 kVAr capacitor"),
        ("At 320 kV a loads, one on each line.", "At 320 kVA loads, one on each line."),
        ("Hook up a 100 kV ADT at the far end", "Hook up a 100 kVA DT at the far end"),
        ("Swap it for a 250 kVa1.", "Swap it for a 250 kVA one."),
        ("Make it 75 k.V.A.", "Make it 75 kVA."),
        ("75 kV a", "75 kVA"),
        ("a 250KVA transformer", "a 250KVA transformer"),
        ("at 11 kV a transformer", "at 11 kV a transformer"),
        ("the 11 kV-side of TR 7", "the 11 kV-side of TR 7"),
        ("Change the rating of TR 7-1000 kVA.", "Change the rating of TR 7 to 1000 kVA."),
        ("Increase the load LD1-350kVA.", "Increase the load LD1 to 350kVA."),
        ("open 2LK1-11KV-081869", "open 2LK1-11KV-081869"),
        ("loads of 10-20 kVA", "loads of 10-20 kVA"),
        ("On do the last two steps.", "Undo the last two steps."),
        ("and do.", "Undo."),
        ("On you", "Undo"),
        ("And do a validation.", "And do a validation."),
        ("and do that", "and do that"),
        ("Put a switch on, do it", "Put a switch on, do it"),
    ],
)
def test_sizes_as_speech_recognition_writes_them(heard: str, written: str) -> None:
    assert units_written(heard) == written


def test_numbers_are_shown_plainly() -> None:
    assert [number(v) for v in (75.0, 112.5, 1000.0, 0.384)] == ["75", "112.5", "1,000", "0.38"]


# --- drawing a network step by step --------------------------------------------------------------------------------


class TestStepByStep:
    def test_a_transformer_a_busbar_two_lines_two_transformers(self) -> None:
        """The owner's sentence. Every step goes on from the one before it; nothing names a place."""
        s = Session(fx.empty(), typical=("3P_11/0.4KV_100KVA",))
        first = s.say("add a transformer", add("transformer"))
        assert done(first) == "Added transformer DT1, 100 kVA, at the start of the feeder (the usual one)"

        bar = s.say("draw a vertical busbar", add("busbar", orientation="vertical"))
        assert done(bar) == "Added BUS 1 at transformer DT1"
        assert bar.bars == {"NEW:N1": "vertical"}  # the end of the transformer itself becomes the bar
        assert len(s.net.sections) == 1

        lines = s.say("then two lines", add("line", count=2))
        assert lines.last == ("section:NEW:S2", "section:NEW:S3")
        assert [d.equipment_id for d in s.net.devices if d.type is DeviceType.OVERHEAD_LINE] == [
            "0.4KV_3P_AL_95MM2"  # carries what a 100 kVA transformer can feed (144 A)
        ] * 2

        two = s.say("then two transformers", add("transformer", count=2))  # one on each line
        assert {s.net.sections[-2].from_node, s.net.sections[-1].from_node} == {"NEW:N2", "NEW:N3"}
        assert two.question == (  # low voltage behind the first one: said before it is drawn
            "The library has no transformer for 0.4 kV, only for 11 kV. Add 2 transformers, 100 kVA each: "
            "DT2 at line S2 and DT3 at line S3 anyway?"
        )

        changed = s.say(
            "make the second one 250 kVA", change({"kind": "transformer", "ordinal": 2}, "rating", "250 kVA")
        )
        assert done(changed) == "Changed transformer DT3 from 100 kVA to 250 kVA"
        assert changed.question is None  # drawn here: "undo" takes it back

    def test_several_steps_in_one_sentence_build_on_each_other(self) -> None:
        s = Session(fx.empty())
        draft = s.say(
            "",  # one sentence, so no words belong to a single step
            add("busbar", orientation="vertical"),
            add("line", count=2, type="50 mm2", length="200 m"),
            add("transformer", count=2, rating="250 kVA"),
        )
        assert done(draft) == (
            "Added BUS 1 at the start of the feeder · Added 2 lines, 200 m each, from BUS 1: S2 and S3 · "
            "Added 2 transformers, 250 kVA each: DT1 at line S2 and DT2 at line S3"
        )
        assert len(draft.commands) > 6 and draft.question is None
        assert draft.did.startswith("added BUS 1 at the start of the feeder; added 2 lines")
        # what "it" means from here on: the last thing drawn, on the copy and for the next sentence
        assert [i.ref() for i in draft.screen.selection] == list(draft.last) == list(draft.show)

    def test_on_a_feeder_without_map_positions(self) -> None:
        s = Session(fx.feeder(positions=False))
        s.say("add a line at S3", add("line", at={"id": "S3"}))
        assert s.net.nodes[-1].lonlat is None

    def test_new_equipment_gets_a_place_on_the_map_away_from_what_is_there(self) -> None:
        s = Session(fx.feeder())
        s.say("add a line at the end of S3 of 500 metres", add("line", at={"id": "S3"}, length="500 m"))
        x, y = s.net.nodes[-1].lonlat or (0.0, 0.0)
        assert x > 77.210 and abs(y - 28.60) < 0.0002  # straight on: S3 runs east
        s.say("add a line to the north", add("line", at={"id": "S3"}, length="500 m", direction="north"))
        x, y = s.net.nodes[-1].lonlat or (0.0, 0.0)
        assert abs(x - 77.206) < 0.0002 and y > 28.604


# --- where it goes -------------------------------------------------------------------------------------------------


class TestWhere:
    def test_the_selection_then_what_was_drawn_last_then_a_question(self) -> None:
        s = Session(fx.feeder())
        question = s.asks("add a 50 kVA load", add("load", rating="50 kVA"))
        assert question.missing == "at" and question.message.startswith("Where should it go?")
        s.selected = ["section:S3"]
        assert (
            done(s.say("add a 50 kVA load", add("load", rating="50 kVA")))
            == "Added load LD2, 50 kVA, at line S3"
        )
        assert s.net.sections[-1].from_node == "N3"

    def test_a_selection_from_before_the_last_step_does_not_count(self) -> None:
        s = Session(fx.feeder())
        s.selected = ["section:S3"]
        s.say("add a line", add("line"))
        s.selected = ["section:S3"]  # the browser has not heard of the new line yet
        s.say("then a 100 kVA transformer", add("transformer", rating="100 kVA"))
        assert s.net.sections[-1].from_node == "FDR:N5"  # the new line's end, not S3's

    def test_a_named_place_beats_both(self) -> None:
        s = Session(fx.feeder())
        s.selected = ["breaker:BRK-1"]
        draft = s.say(
            "add a 40 kW load to the school road transformer",
            add("load", rating="40 kW", at={"label": "school road"}),
        )
        assert done(draft) == "Added load LD2, 40 kW, at School road"
        assert s.net.sections[-1].from_node == "N2"  # behind the transformer
        load = s.net.loads[-1]
        assert (load.kva, load.power_factor_pct) == (pytest.approx(44.444), 90)  # the feeder's usual factor

    def test_two_lines_and_two_transformers_go_one_on_each(self) -> None:
        s = Session(fx.feeder())
        s.say("add two lines at S3", add("line", count=2, at={"id": "S3"}))
        s.say("then two transformers", add("transformer", count=2, rating="75 kVA"))
        assert [x.from_node for x in s.net.sections[-2:]] == ["FDR:N5", "FDR:N6"]

    def test_one_more_after_two_goes_on_from_the_last(self) -> None:
        s = Session(fx.feeder())
        s.say("add two lines at S3", add("line", count=2, at={"id": "S3"}))
        s.selected = []
        s.say("add a transformer", add("transformer", rating="75 kVA"))
        assert s.net.sections[-1].from_node == "FDR:N6"

    @pytest.mark.parametrize(
        ("heard", "args", "loads"),
        [
            ("add a 20 kVA load on each", {"each": True}, 2),
            ("add a 20 kVA load at the end of both lines", {}, 2),  # the words say it, the model did not
            ("add two loads of 20 kVA on each line", {"count": 2, "each": True}, 4),
            ("add four 20 kVA loads, one on each", {"count": 4, "each": True}, 4),
            ("add two loads of 20 kVA each", {"count": 2, "each": True}, 2),  # "each" is about the size
        ],
    )
    def test_on_each(self, heard: str, args: dict[str, Any], loads: int) -> None:
        s = Session(fx.feeder())
        s.say("add two lines at S3", add("line", count=2, at={"id": "S3"}))
        draft = s.try_(heard, add("load", rating="20 kVA", **args))
        assert sum(1 for c in draft.commands if getattr(c, "op", "") == "add_device") == loads

    def test_unclear_how_many_go_where_is_asked(self) -> None:
        s = Session(fx.feeder())
        s.say("add two lines at S3", add("line", count=2, at={"id": "S3"}))
        question = s.asks("add three transformers", add("transformer", count=3, rating="75 kVA"))
        assert question.message == "3 on each of the 2, or all 3 on the last one?"
        assert question.missing == "each" and question.options == ("section:FDR:S5", "section:FDR:S6")

    def test_on_every_line_means_the_new_ones_unless_the_feeder_is_named(self) -> None:
        s = Session(fx.feeder())
        s.say("add two lines at S3", add("line", count=2, at={"id": "S3"}))
        load = add("load", rating="20 kVA", at={"kind": "line", "all": True})
        assert len(s.try_("a 20 kVA load on every line", load).last) == 2
        assert len(s.try_("a 20 kVA load on every line of the feeder", load).last) == 5

    def test_adding_to_many_existing_places_is_read_back(self) -> None:
        s = Session(fx.feeder())
        s.selected = ["section:S1", "section:S2", "section:S3", "spot_load:LD-1", "node:N0"]
        draft = s.try_("add a 5 kVA load on each", add("load", rating="5 kVA", each=True))
        assert draft.question == "Add 5 loads, 5 kVA each?"

    def test_another_transformer_goes_beside_the_first_not_behind_it(self) -> None:
        s = Session(fx.feeder())
        draft = s.say("add another transformer there", add("transformer", at={"label": "school road"}))
        assert s.net.sections[-1].from_node == "N1"
        assert "at the same place as School road" in done(draft)

    def test_switchgear_on_a_line(self) -> None:
        s = Session(fx.feeder())
        s.say("add a breaker on line S3", add("breaker", at={"id": "S3"}))
        breaker = s.net.devices[-1]
        assert (breaker.section_id, breaker.location) == ("S3", DeviceLocation.FROM)  # at its start
        s.say("add a line at the end of S3", add("line", at={"id": "S3"}))
        s.say("then a switch", add("switch", type="load break"))
        switch = s.net.devices[-1]
        assert (switch.section_id, switch.location) == (
            "FDR:S5",
            DeviceLocation.TO,
        )  # drawing goes on: its end
        assert switch.equipment_id == "11KV_LOAD_BREAK_SWITCH_630A"

    def test_a_fuse_on_a_transformer_goes_before_it_and_fits_it(self) -> None:
        s = Session(fx.feeder())
        assert (
            s.refuses("add a fuse to it", add("fuse", at={"id": "TR 7"}))
            == "School road already has fuse FU-9"
        )
        s.say("add a 100 kVA transformer at S3", add("transformer", rating="100 kVA", at={"id": "S3"}))
        draft = s.say("add a fuse on it", add("fuse", at={"which": "selected"}))
        fuse, transformer = s.net.devices[-1], s.net.devices[-2]
        assert fuse.section_id == transformer.section_id
        assert (fuse.location, transformer.location) == (DeviceLocation.FROM, DeviceLocation.TO)
        assert fuse.equipment_id == "11KV_FUSE_10K"  # about twice the 5.2 A of 100 kVA at 11 kV
        assert "sized for the transformer" in done(draft)

    def test_a_load_is_built_on(self) -> None:
        """Something added "at the load" goes beside it: nothing is fed through a load."""
        s = Session(fx.feeder())
        s.say("add a 10 kVA load there too", add("load", rating="10 kVA", at={"id": "LD-1"}))
        assert s.net.sections[-1].from_node == "N2"

    def test_a_busbar_in_the_middle_of_the_feeder_gets_a_section_of_its_own(self) -> None:
        s = Session(fx.feeder())
        draft = s.say(
            "draw it as a horizontal busbar at S1", add("busbar", at={"id": "S1"}, name="Riverside")
        )
        assert done(draft) == "Added BUS Riverside at line S1"
        assert draft.bars == {"FDR:N5": "horizontal"}  # from the words, when the model leaves it out
        assert s.net.sections[-1].from_node == "N1"

    def test_a_place_that_is_not_there(self) -> None:
        s = Session(fx.feeder())
        assert (
            s.refuses("add a fuse to TR 99", add("fuse", at={"id": "TR-99"}))
            == "There is no element TR-99 on this feeder"
        )

    def test_not_more_than_the_limit(self) -> None:
        s = Session(fx.feeder())
        assert "1 to 20" in s.refuses("add 50 lines", add("line", count=50, at={"id": "S3"}))
        s.say("add ten lines", add("line", count=10, at={"id": "S3"}))
        message = s.refuses("three loads on each", add("load", count=3, rating="5 kVA", each=True))
        assert message == f"That would add 30 elements; I can add up to {MAX_ELEMENTS} at a time"


# --- which equipment -----------------------------------------------------------------------------------------------


class TestEquipment:
    def test_nothing_to_go_by_is_a_question_with_the_ratings(self) -> None:
        s = Session(fx.empty())
        question = s.asks("add a transformer", add("transformer"))
        assert question.missing == "rating"
        assert question.message == "What rating of transformer: 75, 100, 250 or 630 kVA?"

    def test_the_feeders_own_comes_before_the_utilitys_usual_one(self) -> None:
        s = Session(fx.feeder(), typical=("3P_11/0.4KV_100KVA",))
        draft = s.say("add a transformer at S3", add("transformer", at={"id": "S3"}))
        assert done(draft) == "Added transformer DT1, 630 kVA, at line S3 (this feeder's usual one)"

    def test_a_rating_the_library_does_not_have_is_never_rounded(self) -> None:
        s = Session(fx.feeder())
        question = s.asks("add an 80 kVA one", add("transformer", rating="80 kVA", at={"id": "S3"}))
        assert question.message == "The library has no 80 kVA transformer for 11 kV. 75 or 100 kVA?"

    def test_a_unit_that_does_not_fit_is_asked_about(self) -> None:
        s = Session(fx.feeder())
        question = s.asks("add a 100 amp transformer", add("transformer", rating="100 A", at={"id": "S3"}))
        assert question.message == "A transformer is rated in kVA. What rating?"

    def test_by_type(self) -> None:
        s = Session(fx.feeder())
        at = {"id": "S3"}
        for said in ("95 sq mm copper", "95 square copper"):
            s.say("a 95 square millimetre copper cable", add("cable", type=said, at=at))
            assert s.net.devices[-1].equipment_id == "11KV_3P_CU_95MM2_XLPE"
        s.say("a 5H fuse", add("fuse", type="5H", at=at))
        assert s.net.devices[-1].equipment_id == "11KV_FUSE_5H"
        s.say("an isolator", add("isolator", at=at))
        assert s.net.devices[-1].equipment_id == "11KV_KNIFE_SWITCH_400A"
        assert s.net.devices[-1].attributes == {"cim_type": "Disconnector"}
        question = s.asks("a pine line", add("line", type="pine", at=at))
        assert question.missing == "type" and question.message.startswith('I could not find "pine"')

    def test_a_single_phase_transformer_gets_a_section_with_its_phases(self) -> None:
        s = Session(fx.feeder())
        s.say("a single phase transformer", add("transformer", type="single phase", at={"id": "S3"}))
        assert s.net.devices[-1].equipment_id == "1P_6.35/0.24KV_25KVA"
        assert s.net.sections[-1].phase is Phase.A

    def test_a_line_goes_on_with_the_conductor_before_it(self) -> None:
        s = Session(fx.feeder())
        s.say("extend S3", add("line", at={"id": "S3"}))
        line = s.net.devices[-1]
        assert (line.equipment_id, line.length_m) == ("11KV_3P_AL_120MM2_BARE", 290)  # the usual length here

    def test_loads_and_generation_need_a_size(self) -> None:
        s = Session(fx.feeder())
        at = {"id": "S3"}
        assert s.asks("add a load", add("load", at=at)).message == "How many kVA is the load?"
        assert s.asks("add a 100 kWh battery", add("battery", rating="100 kWh", at=at)).missing == "rating"
        assert s.asks("add a 50 kW battery", add("battery", rating="50 kW", at=at)).missing == "energy"
        draft = s.say("50 kW and 100 kWh", add("battery", rating="50 kW", energy="100 kWh", at=at))
        assert done(draft) == "Added battery BESS1, 50 kW and 100 kWh, at line S3"
        assert s.net.devices[-1].attributes == {"kw": 50, "kwh": 100, "added_by": "voice"}
        s.say("a 60 kW solar plant", add("pv", rating="60 kW", at=at))
        assert s.net.devices[-1].attributes["kw"] == 60

    def test_kilowatts_and_kilowatt_hours_are_written_for_each_other(self) -> None:
        s = Session(fx.feeder())
        at = {"id": "S3"}
        for i, said in enumerate(({"rating": "40 kWh"}, {"energy": "40 kWh"}), 1):  # solar stores nothing
            assert (
                done(s.say("40 kWh of solar", add("pv", at=at, **said)))
                == f"Added PV system PV{i}, 40 kW, at line S3"
            )
        s.say("50 kW and 100 kW", add("battery", rating="50 kW", energy="100 kW", at=at))
        assert s.net.devices[-1].attributes["kwh"] == 100
        same = add("battery", rating="50 kW", energy="50 kW", at=at)  # one size, sent twice
        assert s.asks("a 50 kW battery", same).missing == "energy"

    def test_the_library_has_none(self) -> None:
        s = Session(fx.feeder())
        assert s.refuses("add a recloser", add("recloser", at={"id": "S3"})) == "The library has no recloser"

    def test_placeholders_and_assumed_records_are_not_offered(self) -> None:
        only = [e for e in fx.library().items if e.id in ("DEFAULT", "11KV_BREAKER_1A")]
        s = Session(fx.feeder(), EquipmentLibrary(items=only))
        assert s.refuses("add a breaker", add("breaker", at={"id": "S3"})) == "The library has no breaker"


# --- changing, switching, removing -----------------------------------------------------------------------------------


class TestExisting:
    """Equipment that was there before is changed only after a "yes"; what voice drew here is changed at once."""

    def test_another_rating(self) -> None:
        s = Session(fx.feeder())
        draft = s.say("change it to 250", change({"label": "school road"}, "rating", "250 kVA"))
        assert draft.question == "Change School road from 630 kVA to 250 kVA?"
        assert s.device(DeviceType.TRANSFORMER, "TR-7").equipment_id == "3P_11/0.4KV_250KVA"
        question = s.asks("make it 700", change({"id": "TR-7"}, "rating", "700"))
        assert question.missing == "value" and "250 or 630 kVA" in question.message
        assert s.refuses("make it 250", change({"id": "TR-7"}, "rating", 250)) == (
            "School road is like that already"
        )

    def test_changes_without_a_yes_when_the_setting_is_off(self) -> None:
        s = Session(fx.feeder())
        draft = Draft(s.net, Picker(s.library), s.state, parse_context({}), confirm_changes=False)
        draft.run("change", {"target": {"id": "TR-7"}, "property": "rating", "value": "250 kVA"})
        assert draft.question is None
        draft.run("remove", {"target": {"id": "LD-1"}})  # but nothing is ever removed without one
        assert draft.question is not None and "remove load LD-1" in draft.question

    @pytest.mark.parametrize(
        ("prop", "value", "text"),
        [
            ("length", "350 metres", "the length of line S1 from 300 m to 350 m"),
            ("rating", "350 metres", "the length of line S1 from 300 m to 350 m"),  # the unit says which
            ("conductor type", "50 mm2", "line S1 from 11KV_3P_AL_120MM2_BARE to 11KV_3P_AL_50MM2_BARE"),
            ("rating", "150 amps", "line S1 from 300 A to 150 A"),
        ],
    )
    def test_a_line(self, prop: str, value: str, text: str) -> None:
        s = Session(fx.feeder())
        draft = s.say(f"set it to {value}", change({"id": "S1"}, prop, value))
        assert done(draft) == f"Changed {text}"

    def test_a_loads_size_is_shared_among_its_customers(self) -> None:
        s = Session(fx.feeder())
        s.say("reduce the load of school road to 150 kVA", change({"id": "TR-7"}, "load", "150 kVA"))
        assert [ld.kva for ld in s.net.loads] == [150]
        s.say("make it 90 kW", change({"id": "LD-1"}, "rating", "90 kW"))
        assert [ld.kva for ld in s.net.loads] == [100]  # at its power factor of 90 %

    def test_a_setting_by_a_loose_name(self) -> None:
        s = Session(fx.feeder())
        draft = s.say("set the tap position to 2", change({"id": "TR-7"}, "tap position", "2"))
        assert draft.question == "Change the tap position of School road from 0 to 2?"
        too_far = s.refuses("set the tap position to 3", change({"id": "TR-7"}, "tap position", "3"))
        assert too_far == "School road: tap position must be within -2..2 for 5 taps"
        message = s.refuses("set the colour", change({"id": "TR-7"}, "colour", "red"))
        assert message.startswith('School road has no "colour". I can change the rating, the name')

    def test_names(self) -> None:
        s = Session(fx.feeder())
        draft = s.say("call it Market", change({"id": "TR-7"}, "name", "Market"))
        assert done(draft) == "Renamed School road to Market"
        assert s.device(DeviceType.TRANSFORMER, "TR-7").label == "Market"
        s.say("add a busbar at S3", add("busbar", at={"id": "S3"}))
        s.say("call it north", change({"which": "selected"}, "name", "north"))
        assert s.net.nodes[-1].label == "BUS North"  # the word that draws it as a bar stays

    def test_a_name_said_in_lower_case_gets_its_capitals(self) -> None:
        s = Session(fx.feeder())
        s.say(
            "a load of 40 kVA called pump house",
            add("load", rating="40 kVA", name="pump house", at={"id": "S3"}),
        )
        assert s.net.devices[-1].label == "Pump House"
        for said, written in (
            ("market square", "Market Square"),
            ("corner of park road", "Corner of Park Road"),
            ("the old mill", "The Old Mill"),
            ("LT panel 3", "LT panel 3"),  # written with capitals already
        ):
            s.say("call it that", ("change", {"target": {"id": "TR-7"}, "property": "name", "value": said}))
            assert s.device(DeviceType.TRANSFORMER, "TR-7").label == written

    def test_turning_a_busbar_changes_only_the_drawing(self) -> None:
        s = Session(fx.feeder())
        s.say("add a busbar at S3", add("busbar", at={"id": "S3"}))
        turned = s.say("make it vertical", change({"which": "selected"}, "orientation", "vertical"))
        assert done(turned) == "Turned BUS 1 vertical"
        assert turned.commands == [] and turned.changed and turned.question is None
        assert "Only busbars" in s.refuses("turn it", change({"id": "TR-7"}, "orientation", "vertical"))

    def test_opening_a_breaker_says_who_loses_supply(self) -> None:
        s = Session(fx.feeder())
        draft = s.say("open the breaker", ("set_state", {"target": {"kind": "breaker"}, "state": "open"}))
        assert draft.question == "Open breaker BRK-1 (1 load loses supply)?"
        breaker = s.device(DeviceType.BREAKER, "BRK-1")
        assert (breaker.state, breaker.phase) == (SwitchState.OPEN, Phase.NONE)
        back = s.say("close it", ("set_state", {"target": {"which": "selected"}, "state": "closed"}))
        assert back.question == "Close breaker BRK-1 (1 load gets supply)?"
        assert s.device(DeviceType.BREAKER, "BRK-1").phase is Phase.ABC
        again = ("set_state", {"target": {"id": "BRK-1"}, "state": "closed"})
        assert s.refuses("close it", again) == "breaker BRK-1 is closed already"
        assert "cannot be opened" in s.refuses(
            "open TR 7", ("set_state", {"target": {"id": "TR-7"}, "state": "open"})
        )

    def test_of_several_switches_only_one_that_is_not_so_yet_can_be_meant(self) -> None:
        def turn(state: str) -> Call:
            return "set_state", {"target": {"kind": "switch"}, "state": state}

        s = Session(fx.town())
        assert s.try_("open the switch", turn("open")).question == "Open switch SW-1 (1 load loses supply)?"
        assert s.say("close the switch", turn("closed")).question == "Close switch SW-2 (1 load gets supply)?"
        s.selected = []
        assert (
            s.refuses("close the switch", turn("closed")) == "switch SW-1 and switch SW-2 are closed already"
        )
        assert s.asks("open the switch", turn("open")).message == "Which one: SW-1 or SW-2?"

    def test_a_transformer_goes_with_the_loads_it_feeds(self) -> None:
        s = Session(fx.feeder())
        draft = s.say("remove the school road transformer", ("remove", {"target": {"label": "school road"}}))
        assert draft.question == "Remove School road with load LD-1?"
        assert {d.uid for d in s.net.devices} == {
            "overhead_line:S1",
            "breaker:BRK-1",
            "overhead_line:S2",
            "fuse:FU-9",
            "overhead_line:S3",
        }
        assert s.net.loads == []
        assert NetworkGraph(s.net).energised_nodes == {n.id for n in s.net.nodes}  # nothing is left hanging

    def test_what_feeds_more_than_loads_is_not_removed(self) -> None:
        s = Session(fx.feeder())
        s.say("add a line behind it", add("line", at={"id": "TR-7"}, type="95"))
        message = s.refuses("remove TR 7", ("remove", {"target": {"id": "TR-7"}}))
        assert message == "School road still feeds 2 elements; remove those first"

    def test_removing_is_always_read_back(self) -> None:
        s = Session(fx.feeder())
        s.say("add a line at S3", add("line", at={"id": "S3"}))
        draft = s.say("remove it", ("remove", {"target": {"which": "selected"}}))
        assert draft.question == "Remove line S5?"  # also what voice drew: a misheard word deletes nothing
        assert len(s.net.sections) == 4 and s.state.last == ()

    def test_a_busbar_goes_and_the_line_that_ends_there_stays(self) -> None:
        s = Session(fx.feeder())
        s.say("add a line at S3", add("line", at={"id": "S3"}))
        s.say("then a busbar", add("busbar"))
        s.say("remove the busbar", ("remove", {"target": {"kind": "busbar"}}))
        assert s.net.nodes[-1].label is None and len(s.net.sections) == 5
        assert "is the start of the feeder" in s.refuses("remove it", ("remove", {"target": {"id": "N0"}}))


class TestConnect:
    def test_a_loop_through_existing_equipment_is_read_back(self) -> None:
        s = Session(fx.feeder())
        draft = s.say("connect S3 to S1", ("connect", {"from": {"id": "S3"}, "to": {"id": "N0"}}))
        assert draft.question == "Connect line S3 to RIVERSIDE with 586 m of line (this closes a loop)?"
        assert {s.net.sections[-1].from_node, s.net.sections[-1].to_node} == {"N3", "N0"}

    def test_what_cannot_be_connected(self) -> None:
        s = Session(fx.feeder())

        def between(a: str, b: str) -> str:
            return s.refuses("connect them", ("connect", {"from": {"id": a}, "to": {"id": b}}))

        assert between("LD-1", "S3") == "One end is at 0.4 kV and the other at 11 kV"
        assert between("S1", "S3") == "They are connected already"
        assert between("S3", "S3") == "Both ends are the same place"
        assert s.asks("connect S3", ("connect", {"from": {"id": "S3"}})).missing == "to"

    def test_the_side_of_a_transformer_follows_from_the_other_end(self) -> None:
        s = Session(fx.feeder())
        s.say("add a line at S3", add("line", at={"id": "S3"}))
        s.say("connect it", ("connect", {"from": {"which": "selected"}, "to": {"label": "school road"}}))
        assert {s.net.sections[-1].from_node, s.net.sections[-1].to_node} == {"FDR:N5", "N1"}


class TestWhatModelsGetWrong:
    @staticmethod
    def sent(heard: str, *wanted: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
        return [c.arguments for c in as_said([ToolCall("c", n, a, "{}") for n, a in wanted], heard)]

    def test_a_place_nobody_said_does_not_count(self) -> None:
        two = {"kind": "transformer", "count": 2}
        for at in ({"kind": "line", "ordinal": -1}, {"kind": "line", "label": "S6"}, {"id": "S6"}):
            assert self.sent("then two transformers", ("add", {**two, "at": at})) == [two]
        on_each = [("add", {**two, "at": {"id": line}}) for line in ("S6", "S7")]
        assert self.sent("then two transformers", *on_each) == [two]  # not four
        one_each = [("add", {"kind": "transformer", "at": {"id": line}}) for line in ("S6", "S7")]
        assert self.sent("then two transformers", *one_each) == [two]

    @pytest.mark.parametrize(
        "size",
        [
            "of 75 kVA",
            "of 75kVA each",
            "of seventy five kVA each",
            "with 75 kVA",
            "with a rating of 75",
            "of 75",
            "of 75 kilovolt amps each",
        ],
    )
    def test_a_size_is_not_a_place(self, size: str) -> None:
        two = {"kind": "transformer", "count": 2, "rating": "75 kVA"}
        on_each = [("add", {**two, "at": {"id": line}}) for line in ("S6", "S7")]
        assert self.sent(f"then two transformers {size}", *on_each) == [two]
        assert self.sent(f"two transformers {size} on it", on_each[0]) == [on_each[0][1]]

    def test_a_place_that_was_said_does(self) -> None:
        for heard, at in (
            ("a transformer at the last line", {"kind": "line", "ordinal": -1}),
            ("S6, a transformer", {"id": "S6"}),
            ("add a transformer, the breaker", {"kind": "breaker"}),  # with the answer to "Where?"
            ("add a transformer", {"ref": "breaker:BRK-1"}),
        ):
            args = {"kind": "transformer", "at": at}
            assert self.sent(heard, ("add", args)) == [args]
        load = {"kind": "load", "count": 2, "rating": "20 kVA"}
        twice = "two loads of 20 kVA and another two of 20 kVA"
        assert self.sent(twice, ("add", load), ("add", load)) == [load, load]

    @pytest.mark.parametrize(
        ("heard", "tool", "sent", "state"),
        [
            ("open the breaker", "set_state", "closed", "open"),
            ("switch off the breaker on S3", "set_state", "closed", "open"),
            ("okay turn it back on", "set_state", "open", "closed"),
            ("switch the breaker on S3 off", "set_state", "closed", "open"),
            ("switch on the breaker", "set_state", "open", "closed"),
            ("close the fuse FU 9 please", "remove", None, "closed"),
            ("close the open switch", "set_state", "open", "closed"),  # which one, not another thing to do
            ("open all the closed breakers", "set_state", "closed", "open"),
            # the words say something else, or not enough
            ("toggle the open breaker", "set_state", "closed", "closed"),
            ("the breaker must not stay open", "set_state", "closed", "closed"),
            ("change it from open to closed", "set_state", "closed", "closed"),
            ("don\N{RIGHT SINGLE QUOTATION MARK}t leave it open", "set_state", "closed", "closed"),
            ("it's open, switch it on", "set_state", "closed", "closed"),
            ("take out the fuse close to TR 7", "remove", None, None),
        ],
    )
    def test_open_and_close_are_what_they_say(
        self, heard: str, tool: str, sent: str | None, state: str | None
    ) -> None:
        args = {"target": {"which": "selected"}, **({"state": sent} if sent else {})}
        (call,) = as_said([ToolCall("c", tool, args, "{}")], heard)
        assert (call.name, call.arguments.get("state")) == ("set_state" if state else "remove", state)

    @pytest.mark.parametrize(
        ("heard", "tool", "sent", "meant"),
        [
            ("remove the last line", "remove", {"ordinal": -1}, {"kind": "line", "ordinal": -1}),
            ("remove the last line", "remove", {"which": "selected"}, {"kind": "line", "ordinal": -1}),
            ("remove the last line from the busbar", "remove", {"ordinal": -1}, {"kind": "line", "ordinal": -1}),
            ("select the second DT and zoom to it", "select", {"ordinal": 2}, {"kind": "transformer", "ordinal": 2}),
            ("remove the last two lines", "remove", {"all": True}, {"kind": "line", "all": True}),
            ("show the breaker's details", "show_properties", {"which": "selected"}, {"kind": "breaker", "which": "selected"}),
            ("make that new line 300 metres", "change", {"which": "selected"}, {"kind": "line", "which": "selected"}),
            ("change the last load to 50 kVA", "change", {"ordinal": -1}, {"kind": "load", "ordinal": -1}),
            ("a load on the second line", "add", {"ordinal": 2}, {"kind": "line", "ordinal": 2}),
            # the words say something else, or not enough
            ("remove the last one", "remove", {"ordinal": -1}, None),
            ("remove it from the busbar", "remove", {"which": "selected"}, None),
            ("select the second DT and zoom to it", "zoom_to", {"which": "selected"}, None),
            ("remove the last one on the line", "remove", {"ordinal": -1}, None),
            ("show the breaker of the last line", "show_properties", {"which": "selected"}, None),
            ("select the last load break switch", "select", {"ordinal": -1}, None),
            ("set the load to 50 kVA", "change", {"which": "selected"}, None),  # of the selected transformer
            ("draw the second line at the end", "add", {"which": "selected"}, None),
            ("remove the last line", "remove", {"id": "S7"}, None),
        ],
    )  # fmt: skip
    def test_the_kind_that_was_named(
        self, heard: str, tool: str, sent: dict[str, Any], meant: dict[str, Any] | None
    ) -> None:
        key = "at" if tool == "add" else "target"
        (args,) = self.sent(heard, (tool, {key: sent}))
        assert args == {key: meant or sent}

    def test_the_last_line_is_not_the_last_transformer(self) -> None:
        s = Session(fx.feeder())
        s.say("two lines at S3", add("line", count=2, at={"id": "S3"}))
        s.say("then two transformers", add("transformer", count=2, rating="100 kVA"))
        (args,) = self.sent("remove the last line", ("remove", {"target": {"ordinal": -1}}))
        assert (s.try_("remove the last line", ("remove", args)).question or "").startswith("Remove line S6")

    def test_what_a_panel_does_says_nothing_about_a_breaker(self) -> None:
        wanted = [ToolCall("a", "close_panel", {"panel": "chat"}, "{}"), ToolCall("b", "remove", {}, "{}")]
        assert as_said(wanted, "close the chat and zap it") == wanted

    @pytest.mark.parametrize(
        ("heard", "tools", "lacks"),
        [
            ("open the schematic and draw a busbar at S3", ["set_view"], True),
            ("open the schematic and draw a busbar at S3", ["set_view", "add"], False),
            ("go to the map and please zoom in", ["set_view"], True),
            ("add a busbar, then two lines, then two transformers", ["add", "add"], True),
            ("close the chat. Fit the view", ["close_panel"], True),
            ("then two transformers", ["add"], False),
            ("select the breaker and show me its details", ["show_properties"], False),
            ("add a line and a transformer", ["add"], False),  # one step for all it can tell
            ("add a load at S3 and run a load flow", ["plan_network"], False),  # all of it for the assistant
            ("open the breaker and close the fuse", ["ask_user"], False),
            ("open the schematic and draw a busbar", [], False),
        ],
    )
    def test_an_answer_that_lacks_a_step(self, heard: str, tools: list[str], lacks: bool) -> None:
        replied = [ToolCall("c", tool, {"n": i}, "{}") for i, tool in enumerate(tools)]
        assert lacks_a_step(replied, heard) is lacks

    def test_a_place_said_once_is_the_busbars(self) -> None:
        bar, lines = {"kind": "busbar", "at": {"id": "S3"}}, {"kind": "line", "count": 3}
        both = [("add", bar), ("add", {**lines, "at": {"id": "S-3", "kind": "line"}})]
        assert self.sent("at S3 I want a busbar with three lines", *both) == [bar, lines]
        assert self.sent("a busbar at S3 and three lines at S3 as well", *both) == [b for _, b in both]
        first, second = ({"kind": "line", "ordinal": n} for n in (1, 2))
        each = [("add", {"kind": "busbar", "at": first}), ("add", {"kind": "load", "at": second})]
        assert self.sent("a busbar on the first line and a load on the second", *each) == [e for _, e in each]

    def test_another_place_than_the_one_said(self) -> None:
        s = Session(fx.feeder())
        load = add("load", rating="60 kVA", at={"id": "S3"})
        assert "at breaker BRK-1" in done(s.try_("sixty kVA, and put it at the breaker rather", load))
        assert "at line S3" in done(s.try_("sixty kVA at S3, next to the breaker", load))

    @pytest.mark.parametrize("at", [{}, {"at": {"which": "selected"}}, {"at": {"id": "S3"}}])
    @pytest.mark.parametrize(
        ("heard", "place"),
        [
            ("a 20 kVA load on the transformer", "at School road"),
            ("a 20 kVA load at the end of line S1", "at line S1"),
            ("a 20 kVA load behind transformer TR 7", "at School road"),
            ("a 20 kVA load after the school road transformer", "at School road"),
            # what is selected: S3
            ("a 20 kVA load", "at line S3"),
            ("a 20 kVA load here, close to TR 7", "at line S3"),
            ("a 20 kVA load on it, as big as LD 1", "at line S3"),
            ("a 20 kVA load, half of LD 1", "at line S3"),
            ("a 20 kVA load somewhere between TR 7 and S1", "at line S3"),
        ],
    )
    def test_a_place_that_was_said_beats_the_selection(
        self, heard: str, place: str, at: dict[str, Any]
    ) -> None:
        s = Session(fx.feeder())
        s.selected = ["section:S3"]
        assert done(s.try_(heard, add("load", rating="20 kVA", **at))) == f"Added load LD2, 20 kVA, {place}"

    def test_a_place_the_model_left_out(self) -> None:
        s = Session(fx.feeder())
        line = add("line", length="200 m", direction="north")
        assert "from line S3" in done(s.try_("extend S3 by another two hundred metres to the north", line))
        assert "from School road" in done(s.try_("draw a line behind the school road transformer", line))
        assert "from breaker BRK-1" in done(s.try_("draw a line from the breaker, going north", line))
        for unclear in ("draw a line", "draw a line from S3 to TR 7"):
            assert s.asks(unclear, line).message.startswith("Where should it go?")

    def test_a_type_the_model_left_out(self) -> None:
        s = Session(fx.feeder())
        s.say("put a load break switch on line S3", add("switch", at={"id": "S3"}))
        assert s.device(DeviceType.SWITCH, "SW1").equipment_id == "11KV_LOAD_BREAK_SWITCH_630A"
        s = Session(fx.feeder())
        asked = s.asks("a switch for the load at the end of S1", add("switch", at={"id": "S1"}))
        assert asked.message == "What rating of switch: 400 or 630 A?"
        lines = (("OH_11KV_50MM2", 150), ("CU_11KV_95MM2", 300))
        library = [
            Equipment(type=EquipmentType.OVERHEAD_LINE, id=name, rated_kv=11, phases=3, rated_current_a=amps)
            for name, amps in lines
        ]
        s = Session(fx.empty(), EquipmentLibrary(items=library))
        assert "rating of line: 150 or 300 A" in s.asks("oh, draw a line", add("line")).message
        assert (
            s.say("oh, draw a copper line", add("line")) and s.net.devices[0].equipment_id == "CU_11KV_95MM2"
        )

    @pytest.mark.parametrize("which", [(-1, -2), (1, 2), (2, 1)])
    def test_two_removals_mean_what_was_there_before_the_first(self, which: tuple[int, int]) -> None:
        s = Session(fx.feeder())
        s.say("two lines at S3", add("line", count=2, at={"id": "S3"}))
        draft = s.try_(
            "delete both lines", *(("remove", {"target": {"kind": "line", "ordinal": n}}) for n in which)
        )
        assert {c.id for c in draft.commands if c.op == "remove_section"} == {"FDR:S5", "FDR:S6"}

    def test_what_went_with_the_one_before_is_not_removed_again(self) -> None:
        s = Session(fx.feeder())
        s.say("a transformer at S3", add("transformer", rating="100 kVA", at={"id": "S3"}))
        s.say("a load on it", add("load", rating="40 kVA"))
        transformer, load = ({"target": {"kind": kind}} for kind in ("transformer", "load"))
        draft = s.try_("delete the transformer and its load", ("remove", transformer), ("remove", load))
        assert draft.question == "Remove transformer DT1 with load LD2?"

    def test_a_name_said_with_its_kind(self) -> None:
        s = Session(fx.feeder())
        draft = s.say("a busbar after it", add("busbar", at={"label": "school road transformer"}))
        assert "at School road" in draft.did


# --- nothing half done, nothing twice --------------------------------------------------------------------------------


class TestDraft:
    def test_a_call_that_stops_half_way_leaves_nothing_behind(self, monkeypatch: pytest.MonkeyPatch) -> None:
        s = Session(fx.feeder())
        draft = s.try_("add a line at S3", add("line", at={"id": "S3"}))
        before = (list(draft.commands), draft.last, set(draft.drawn), draft.editor.network())

        def breaks(*_: Any, **__: Any) -> str:
            raise RuntimeError("no")

        monkeypatch.setattr(draft, "_new_device", breaks)  # the node and the section are there by then
        with pytest.raises(RuntimeError):
            draft.run("add", {"kind": "line"}, "then another")
        assert (list(draft.commands), draft.last, set(draft.drawn), draft.editor.network()) == before

    def test_new_names_are_not_taken_yet(self) -> None:
        net = fx.feeder()
        net.devices.append(
            Device(id="X1", type=DeviceType.TRANSFORMER, section_id="S3", label="DT 1", equipment_id=None)
        )
        s = Session(net)
        s.say("add a 75 kVA transformer", add("transformer", rating="75 kVA", at={"id": "S1"}))
        assert s.net.devices[-1].id == "FDR:DT2"  # "DT 1" is how someone says DT1

    def test_a_named_group_is_numbered(self) -> None:
        s = Session(fx.feeder())
        s.say("add two loads", add("load", count=2, rating="5 kVA", at={"id": "S3"}, name="Shop"))
        assert [d.label for d in s.net.devices[-2:]] == ["Shop 1", "Shop 2"]

    def test_it_works_on_a_large_feeder_in_well_under_a_second(self) -> None:
        s = Session(fx.feeder())
        for _ in range(12):
            s.say("add twenty lines", add("line", count=20, at={"id": "S3"}))
            s.selected = []
        assert len(s.net.sections) > 240
        started = time.perf_counter()
        s.say("add a load on each", add("load", rating="5 kVA", each=True))
        assert time.perf_counter() - started < 2.0


# --- what lasts between utterances -----------------------------------------------------------------------------------


class TestState:
    def test_undo_brings_back_what_was_drawn_before(self) -> None:
        s = Session(fx.feeder())
        s.say("add a line at S3", add("line", at={"id": "S3"}))
        first = (s.state.last, s.state.drawn)
        s.say("then a transformer", add("transformer", rating="75 kVA"))
        assert s.state.last == ("transformer:FDR:DT1",) and s.state.steps[-1].record_id == 2
        s.state.undone(s.screen)
        assert (s.state.last, s.state.drawn) == first and len(s.state.steps) == 1

    def test_another_feeder_starts_afresh(self) -> None:
        s = Session(fx.feeder())
        s.say("add a line at S3", add("line", at={"id": "S3"}))
        s.state.waiting = Waiting(ToolCall("c", "add", {}, "{}"), "rating", "What rating?")
        assert s.state.on("FDR").last and s.state.waiting
        s.state.on("OTHER")
        assert (s.state.last, s.state.steps, s.state.waiting) == ((), [], None)

    def test_questions_are_forgotten_after_a_while(self, monkeypatch: pytest.MonkeyPatch) -> None:
        now = [1000.0]
        monkeypatch.setattr(state_module, "_clock", lambda: now[0])
        state = DrawState().on("FDR")
        waiting = Waiting(ToolCall("c", "add", {"kind": "load"}, "{}"), "rating", "How many kVA is the load?")
        for asked in (waiting, Pending("Remove DT1?", undo=7)):
            now[0], asked.until = 1000.0, 1000.0 + state_module.ASK_TTL_S
            state.asks(asked)
            assert state.on("FDR").asking and state.prompt()["app_asked"] == asked.question
            now[0] += state_module.ASK_TTL_S + 1
            assert not state.on("FDR").asking and state.prompt() == {}

    def test_what_the_model_is_told(self) -> None:
        s = Session(fx.feeder())
        s.say("add two lines at S3", add("line", count=2, at={"id": "S3"}))
        assert s.state.prompt() == {"last_drawn": ["S5", "S6"]}
        s.state.asks(
            Waiting(ToolCall("c", "add", {"kind": "load"}, "{}"), "rating", "How many kVA is the load?")
        )
        assert s.state.prompt() == {
            "last_drawn": ["S5", "S6"],
            "app_asked": "How many kVA is the load?",
            "about": {"tool": "add", "kind": "load"},
        }


class TestDrawnTargets:
    """Descriptions are looked up among what was just drawn before the rest of the feeder."""

    net = fx.feeder()
    found = elements(net, fx.library())
    screen = parse_context({"active_feeder": "FDR"})
    drawn = Drawn(last=("section:S3",), all=frozenset({"section:S3", "section:S2"}))

    def refs(self, target: Target, **kw: Any) -> list[str]:
        return resolve(target, self.found, self.screen, self.drawn, **kw).refs

    def test_the_line_is_the_one_just_drawn(self) -> None:
        assert self.refs(Target(kind="line")) == ["section:S3"]
        assert self.refs(Target(which="selected")) == ["section:S3"]
        assert self.refs(Target(which="last_added")) == ["section:S3"]
        assert self.refs(Target(kind="line", all=True)) == ["section:S3"]
        assert self.refs(Target(kind="line", all=True), whole=True) == [
            "section:S1",
            "section:S2",
            "section:S3",
        ]

    def test_the_second_of_what_was_drawn_here_then_of_the_feeder(self) -> None:
        assert self.refs(Target(kind="line", ordinal=2)) == ["section:S3"]  # S2 and S3 were drawn here
        assert self.refs(Target(kind="line", ordinal=3)) == ["section:S3"]

    def test_the_start_of_the_feeder(self) -> None:
        for word in ("source", "the substation", "start"):
            assert self.refs(Target(id=word.removeprefix("the "))) == ["node:N0"]

    def test_all_of_them(self) -> None:
        lines = Target(kind="line", all=True)
        assert feeder_wide(lines, "select all lines") and not feeder_wide(lines, "select both lines")
        assert not feeder_wide(lines, "a load on every line", adding=True)
        assert feeder_wide(lines, "a load on every line of the feeder", adding=True)

    def test_a_selection_from_before_the_edit_is_not_it(self) -> None:
        screen = parse_context({"active_feeder": "FDR", "selected": {"type": "breaker", "id": "BRK-1"}})
        stale = Drawn(("section:S3",), frozenset({"section:S3"}), ("breaker:BRK-1",))
        it = Target(which="selected")
        assert resolve(it, self.found, screen, stale).refs == ["section:S3"]
        assert resolve(it, self.found, screen, self.drawn).refs == ["breaker:BRK-1"]


# --- short answers ---------------------------------------------------------------------------------------------------


class TestAnswers:
    net = fx.feeder()
    found = elements(net, fx.library())

    def waiting(self, missing: str, *options: str, **args: Any) -> Waiting:
        return Waiting(ToolCall("c", "add", args, "{}"), missing, "?", options=options)

    def answer(self, waiting: Waiting, said: str, selected: str | None = None) -> dict[str, Any] | None:
        kind, _, id_ = (selected or "").partition(":")
        screen = parse_context(
            {"active_feeder": "FDR", "selected": {"type": kind, "id": id_} if selected else None}
        )
        return answer(waiting, said, self.found, screen, Drawn())

    @pytest.mark.parametrize(
        ("missing", "said", "size"),
        [
            ("rating", "75", (75, None)),
            ("rating", "Make it 75 kVA, please.", (75, "kVA")),
            ("rating", "a hundred kVA", (100, "kVA")),
            ("length", "two hundred metres.", (200, "m")),
        ],
    )
    def test_a_size(self, missing: str, said: str, size: tuple[float, str | None]) -> None:
        got = self.answer(self.waiting(missing, kind="transformer"), said)
        assert got is not None and got["kind"] == "transformer"
        assert quantity(got[missing]) == size

    def test_a_word(self) -> None:
        assert self.answer(self.waiting("state"), "closed") == {"state": "closed"}
        assert self.answer(self.waiting("state"), "I am not sure") is None
        assert self.answer(self.waiting("value"), "call it Market") == {"value": "Market"}

    def test_a_new_rating(self) -> None:
        rating = self.waiting("value", property="rating")
        for said, value in (
            ("let's use the 250 one", "250"),
            ("the 250 kVA one", "250 kva"),
            ("twenty one", "twenty one"),
        ):
            got = self.answer(rating, said)
            assert got is not None and got["value"].lower() == value
        assert self.answer(rating, "whatever is cheapest") is None  # for the model
        assert self.answer(rating, "100 kVA, and call it Market") is None
        got = self.answer(self.waiting("rating", kind="load"), "the 60 kVA transformer please")
        assert got is not None and quantity(got["rating"]) == (60, "kVA")
        for more in ("60kVA, and put it at the breaker rather", "60 kVA then a fuse", "75 at the last line"):
            assert self.answer(self.waiting("rating", kind="load"), more) is None

    def test_a_place(self) -> None:
        at = self.waiting("at", kind="load")
        assert self.answer(at, "at the breaker") == {"kind": "load", "at": {"ref": "breaker:BRK-1"}}
        assert self.answer(at, "TR 7") == {"kind": "load", "at": {"ref": "transformer:TR-7"}}
        assert self.answer(at, "on school road") == {"kind": "load", "at": {"ref": "transformer:TR-7"}}
        assert self.answer(at, "here", "section:S3") == {"kind": "load", "at": {"ref": "section:S3"}}
        assert self.answer(at, "the line") is None  # three of them

    def test_one_of_the_options(self) -> None:
        which = self.waiting("target", "section:S1", "section:S3")
        assert self.answer(which, "the second one") == {"target": {"ref": "section:S3"}}
        assert self.answer(which, "S1") == {"target": {"ref": "section:S1"}}
        assert self.answer(which, "the last one") == {"target": {"ref": "section:S3"}}
        assert self.answer(which, "the fifth one") is None
        assert self.answer(which, "S2") is None  # not one of them

    def test_on_each_or_the_last(self) -> None:
        each = self.waiting("each", "section:S1", "section:S3", kind="load")
        assert self.answer(each, "on each") == {"kind": "load", "each": True}
        assert self.answer(each, "only on the last one") == {"kind": "load", "at": {"ref": "section:S3"}}

    @pytest.mark.parametrize(
        "said",
        ["select the breaker", "zoom in", "what is the largest one", "add a line instead", "undo that",
         "I think it should probably be about seventy five kVA"],
    )  # fmt: skip
    def test_a_new_request_is_no_answer(self, said: str) -> None:
        assert self.answer(self.waiting("rating", kind="transformer"), said) is None
        assert self.answer(self.waiting("at", kind="transformer"), said) is None


def test_every_device_type_can_be_drawn() -> None:
    assert set(DEVICE_OF.values()) == set(DeviceType)
