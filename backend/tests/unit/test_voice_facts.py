"""What the voice agent can say about a feeder (docs/voice-agent.md section 6): what a lookup finds, the same in words by
code, and whether an answer keeps to it. The feeder is ``town()`` of tests/fixtures/drawing.py."""

from __future__ import annotations

import json
from typing import Any

import pytest

from gridwright.domain.enums import DeviceType
from gridwright.domain.network import Device, Node, Section
from gridwright.voice.facts import LISTED, RESULT_MAX, Facts, about_it, all_told, invented, named, told
from tests.fixtures import drawing as fx


@pytest.fixture(scope="module")
def facts() -> Facts:
    return Facts(fx.town(), fx.library(), name="FEEDER ONE", nominal_kv=11.0)


def of_kind(facts: Facts, kind: DeviceType) -> dict[str, Any]:
    return facts.of([e for e in facts.elements if e.kind == kind.value])


class TestFacts:
    def test_one_element_with_all_that_is_known_of_it(self, facts: Facts) -> None:
        assert facts.about(["transformer:TR-10"]) == {
            "id": "TR-10",
            "kind": "transformer",
            "size": "100 kVA",
            "voltage": "11/0.4 kV",
            "type": "3P_11/0.4KV_100KVA",
            "fed_by": "line S7",
            "feeds": ["load LD-4"],
            "behind_it": "1 load (60 kVA)",
            "supply": "none, switch SW-2 is open",
        }
        assert facts.about(["breaker:BRK-1"]) == {
            "id": "BRK-1",
            "kind": "breaker",
            "size": "630 A",
            "state": "closed",
            "voltage": "11 kV",
            "type": "11KV_BREAKER_630A",
            "fed_by": "RIVERSIDE",
            "feeds": ["line S1"],
            "behind_it": "4 transformers, 4 loads (520 kVA)",
        }
        switch = facts.about(["switch:SW-2"]) or {}
        assert switch["state"] == "open" and "supply" not in switch  # it is not the switch that has none
        node = facts.about(["node:N3"]) or {}
        assert node["connected"] == ["line S3", "switch SW-1", "switch SW-2", "line S9"]
        assert facts.about(["fuse:gone"]) is None and facts.about([]) is None

    def test_what_is_selected_is_a_list_from_three_on(self, facts: Facts) -> None:
        two = facts.about(["transformer:TR-7", "transformer:TR-8"]) or {}
        assert two["found"] == 2 and "fed_by" in two["elements"][0]
        three = facts.about([f"transformer:TR-{n}" for n in (7, 8, 9)]) or {}
        assert three["largest_first"][0] == {"id": "TR-7", "name": "School road", "size": "630 kVA"}

    def test_several_with_what_they_come_to(self, facts: Facts) -> None:
        transformers = of_kind(facts, DeviceType.TRANSFORMER)
        assert transformers["found"] == 4 and transformers["together"] == "1,080 kVA"
        assert transformers["of_size"] == {"100 kVA": 2, "630 kVA": 1, "250 kVA": 1}
        switches = of_kind(facts, DeviceType.SWITCH)
        assert (switches["open"], switches["closed"], switches["open_ones"]) == (1, 1, ["SW-2"])
        lines = of_kind(facts, DeviceType.OVERHEAD_LINE)
        assert lines["kinds"] == {"lines": 6} and lines["length_together"] == "2,040 m"
        assert [row["id"] for row in lines["largest_first"]] == ["S9", "S5", "S1", "S3", "S2", "S7"]

    def test_a_long_list_is_cut_to_the_largest_ones(self) -> None:
        net = fx.town()
        more = range(100, 160)
        net = net.model_copy(
            update={
                "nodes": [*net.nodes, *(Node(id=f"M{n}") for n in more)],
                "sections": [
                    *net.sections,
                    *(Section(id=f"T{n}", from_node="N3", to_node=f"M{n}") for n in more),
                ],
                "devices": [
                    *net.devices,
                    *(
                        Device(id=f"T{n}", type=DeviceType.CABLE, section_id=f"T{n}", length_m=n)
                        for n in more
                    ),
                ],
            }
        )
        facts = Facts(net, fx.library())
        found = [e for e in facts.elements if e.kind in ("cable", "overhead_line")]
        lines = facts.of(found)
        assert lines["found"] == 66 and lines["kinds"] == {"cables": 60, "lines": 6}
        assert lines["largest_first"][0]["id"] == "S9" and len(lines["largest_first"]) <= LISTED
        assert lines["smallest"]["id"] == "T100"
        assert len(json.dumps(facts.of(facts.elements), ensure_ascii=False)) <= RESULT_MAX


class TestInWords:
    def test_a_result(self, facts: Facts) -> None:
        assert told(facts.about(["transformer:TR-7"]) or {}) == (
            "Transformer School road (TR-7), 630 kVA, 11/0.4 kV. Fed by line S2, feeds load LD-1"
        )
        assert told(facts.about(["transformer:TR-10"]) or {}).endswith("feeds load LD-4. Without supply")
        assert told(of_kind(facts, DeviceType.SWITCH)) == "2 switches: SW-1 630 A and SW-2 400 A (open)"
        assert told(of_kind(facts, DeviceType.OVERHEAD_LINE)) == (
            "6 lines: S9 600 m, S5 450 m, S1 300 m, S3 290 m and 2 more"
        )
        assert (
            told({"found": 0, "note": "There is no fuse on this feeder"}) == "There is no fuse on this feeder"
        )

    def test_several_results(self, facts: Facts) -> None:
        one, two = (facts.about([f"switch:SW-{n}"]) or {} for n in (1, 2))
        assert all_told([one, two, one]) == f"{told(one)}. {told(two)}"
        assert (
            all_told([facts.feeder()] * 2 + [one] + [facts.of(facts.elements)] * 9).count("FEEDER ONE") <= 1
        )

    @pytest.mark.parametrize(
        "said",
        ["What is this?", "what's that", "What am I looking at?", "tell me about it", "Describe this one.",
         "so what is this exactly", "tell me what this is", "what is selected", "What\N{RIGHT SINGLE QUOTATION MARK}s this?"],
    )  # fmt: skip
    def test_what_is_this(self, said: str) -> None:
        assert about_it(said)

    @pytest.mark.parametrize(
        "said", ["what is this worth", "what is it doing", "what is the load", "show me this"]
    )
    def test_anything_else_is_not(self, said: str) -> None:
        assert not about_it(said)


class TestInvented:
    KNOWN = (
        '{"id": "TR-7", "size": "630 kVA"} {"id": "TR-8", "size": "250 kVA"} {"found": 6, "length_together": "2,040 m"} '
        '{"map":{"center":[77.20528,28.5985],"zoom":14.2}}'
    )

    @pytest.mark.parametrize(
        "answer",
        [
            "TR-7 is 630 kVA.",
            "It is 0.63 MVA.",
            "There are six lines, about 2 km together.",
            "The zoom is at level 14.",
            "TR 7 is 630 kVA and TR 8 is 250 kVA, so 380 kVA bigger.",
            "TR 7 (630 kVA) is 2.5 times TR 8 (250 kVA).",
            "One of them is open.",
            "Yes.",
        ],
    )
    def test_it_keeps_to_what_is_known(self, answer: str) -> None:
        assert not invented(answer, self.KNOWN)

    @pytest.mark.parametrize(
        "answer",
        [
            "TR-7 is 400 kVA.",
            "There are 5 lines.",
            "It is TR-12.",
            "It is 380 kVA bigger.",
            "They are 3 km long.",
        ],
    )
    def test_it_does_not(self, answer: str) -> None:
        assert invented(answer, self.KNOWN)

    def test_the_elements_an_answer_names(self, facts: Facts) -> None:
        found = [e for e in facts.elements if e.kind == "transformer"]
        assert named("The biggest one is School road.", found) == ("transformer:TR-7",)
        assert named("TR 9 and TR-10 are both 100 kVA.", found) == ("transformer:TR-10", "transformer:TR-9")
        assert named("There are 4 of them.", found) == ()
