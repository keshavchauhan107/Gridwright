"""The results table in the chat (tool study_table), what a scenario asks the library for, and the what-if card's notes.

The service's own side is tested in gridwright-study/tests; here its HTTP answers are canned.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from gridwright.agents import study_table
from gridwright.agents.genui import UiBuilder
from gridwright.agents.narrate import describe
from gridwright.agents.prompts import SPECIALISTS, SUPERVISOR_TOOLS
from gridwright.agents.rules_planner import RulePlanner, _study_intent
from gridwright.agents.threads import Thread
from gridwright.agents.tools import ToolContext, execute
from gridwright.core.errors import ValidationFailedError
from gridwright.domain.enums import EquipmentType
from gridwright.geo.osm import GeoService
from gridwright.knowledge.service import KnowledgeService
from gridwright.services.container import Services
from gridwright.services.gridwright_study_client import GridStudyClient, scenario_equipment, study_digest

SID = "st_20270102_000000_abc123"
DTS = [
    {"id": "transformer:DT-1", "node": "N1", "rating_kva": 400.0, "kw": 347.6, "kvar": 63.9, "kva": 353.4,
     "pf": 0.9835, "loading_pct": 88.36, "spare_kva": 46.6, "losses_kw": 2.59},
    {"id": "transformer:DT-2", "node": "N2", "rating_kva": 990.0, "kw": 841.1, "kvar": 160.4, "kva": 856.3,
     "pf": 0.9823, "loading_pct": 86.49, "spare_kva": 133.7, "losses_kw": 6.01},
]  # fmt: skip


def table(rows: list[dict[str, Any]] | None = None, **over: Any) -> dict[str, Any]:
    rows = DTS if rows is None else rows
    return {
        "study_id": SID, "feeder": "F1", "levels": [1.0], "kind": "transformers", "level": 1.0, "case": "base",
        "sort": "loading_pct", "order": "desc", "unit": "%", "total": 334, "matched": len(rows), "rows": rows,
        "totals": {"kw": 1188.7}, "asked": {}, "scenario_name": None, "overlays": ["loading", "voltage"],
    } | over  # fmt: skip


def program(name: str, r: dict[str, Any]) -> str:
    ui = UiBuilder()
    ui.from_tool(name, r)
    return ui.program() or ""


class Service:
    """Stands in for the study service: keeps what it was asked and answers with canned JSON."""

    def __init__(self, feeder: str) -> None:
        self.feeder = feeder
        self.submitted: list[dict[str, Any]] = []
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self.study: dict[str, Any] = {
            "study_id": SID,
            "feeder": feeder,
            "status": "done",
            "overlays": {"loading": "/l"},
        }
        self.rows = table(feeder=feeder)
        self.down = False

    def connect(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service = self

        async def submit(_: GridStudyClient, body: dict[str, Any], what_if: bool) -> dict[str, Any]:
            service.submitted.append(body | {"what_if": what_if})
            return service.study

        async def get(_: GridStudyClient, study_id: str) -> dict[str, Any]:
            return service.study | {"study_id": study_id}

        async def call(_: GridStudyClient, method: str, path: str, **kwargs: Any) -> httpx.Response:
            service.queries.append((f"{method} {path}", kwargs.get("params") or {}))
            return httpx.Response(200, json=service.rows)

        monkeypatch.setattr(GridStudyClient, "submit", submit)
        monkeypatch.setattr(GridStudyClient, "get", get)
        monkeypatch.setattr(GridStudyClient, "_call", call)


@pytest.fixture
def ctx(services: Services) -> ToolContext:
    async def emit(event: dict[str, Any]) -> None:
        pass

    services.settings.study_url = "http://study.test"
    return ToolContext(services=services, geo=GeoService(services.settings), knowledge=KnowledgeService(services),
                       thread=Thread(), emit=emit)  # fmt: skip


@pytest.fixture
async def service(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch) -> Service:
    feeder = (await ctx.services.hierarchy.get()).feeders[0].code
    ctx.thread.entities["active_feeder"] = feeder
    s = Service(feeder)
    s.connect(monkeypatch)
    return s


# ---------------------------------------------------------------------------------------------- the tool
async def test_without_a_study_todays_network_is_solved_first(ctx: ToolContext, service: Service) -> None:
    r = await execute(ctx, "study_table", {"kind": "transformers", "at_least": 80, "level": 0.5})
    sent = service.submitted[0]
    assert (
        sent["study_type"] == "powerflow"
        and sent["options"] == {"load_levels": [0.5]}
        and not sent["what_if"]
    )
    assert sent["network"]["feeder_code"] == service.feeder
    path, params = service.queries[0]
    assert path == f"GET /studies/{SID}/elements"
    assert params == {"kind": "transformers", "top": 10, "at_least": 80.0, "level": 0.5}
    assert r["rows"][0]["loading_pct"] == 88.36 and r["rows_shown"] == 2 and r["asked"] == {"at_least": 80.0}
    card = ctx.ui.program() or ""
    assert "Transformers by loading" in card and "DT-1" in card and "Map: loading" in card


async def test_rows_of_a_given_study(ctx: ToolContext, service: Service) -> None:
    service.study |= {"scenario_name": "+20 % load", "delta": {}}
    service.rows = table(case="change", feeder=service.feeder)
    args = {
        "study_id": SID,
        "kind": "transformers",
        "case": "change",
        "ids": ["DT-1", "DT-2"],
        "where": {"lateral": "S4"},
    }
    r = await execute(ctx, "study_table", args)
    assert not service.submitted and r["scenario_name"] == "+20 % load"
    assert service.queries[0][1] | {} == {
        "kind": "transformers", "case": "change", "top": 10, "ids": "DT-1,DT-2", "where": ["lateral:S4"],
    }  # fmt: skip


async def test_rows_of_a_study_from_before_an_edit_say_so(
    ctx: ToolContext, service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rows of a stored study must not pass for today's network once the feeder was edited."""

    async def revision(_: GridStudyClient, body: dict[str, Any]) -> str:
        return "b" * 64

    monkeypatch.setattr(GridStudyClient, "revision", revision)
    question = "Which transformer has the highest loading in that scenario?"
    ctx.thread.entities["last_study"] = {"study_id": SID, "what_if": True}
    for stored, changed in (("b" * 64, False), ("a" * 64, True)):
        service.study |= {"input_revision": stored}
        ctx.ui = UiBuilder()
        r = await execute(ctx, "study_table", {"study_id": SID, "kind": "transformers"})
        assert r["network_state"] == ("changed" if changed else "current") and ("note" in r) == changed
        card = ctx.ui.program() or ""
        assert ("today's network" in card) != changed
        assert ("Run again" in card) == changed and ("the network as it was" in card) == changed
        reply = await RulePlanner().reply(ctx, question)
        assert ("changed after this study ran" in reply.text) == changed
    service.study.pop("input_revision")
    assert (await execute(ctx, "study_table", {"kind": "transformers"}))["network_state"] == "current"


async def test_a_failed_power_flow_is_told(ctx: ToolContext, service: Service) -> None:
    service.study = {"study_id": SID, "feeder": service.feeder, "status": "failed", "error": "no source"}
    assert await execute(ctx, "study_table", {"kind": "nodes"}) == {"error": "no source"}
    assert not service.queries


def test_the_model_gets_a_bounded_number_of_rows() -> None:
    many = [DTS[0] | {"id": f"transformer:DT-{i}", "section": f"S{i}", "phases": "ABC"} for i in range(50)]
    out = study_table.for_model(table(many))
    assert len(json.dumps(out["rows"])) <= study_table.MAX_MODEL_CHARS
    assert out["matched"] == 50 and 5 < out["rows_shown"] == len(out["rows"]) < 50
    assert "section" not in out["rows"][0]
    assert study_table.for_model(table(many[:1]), named=True)["rows"][0]["section"] == "S0"


def test_progress_line() -> None:
    assert (
        describe("study_table", {"kind": "transformers", "sort": "loading_pct"})
        == "Reading transformers by loading"
    )
    assert describe("study_table", {"kind": "nodes", "ids": ["N47"]}) == "Reading nodes N47 by result"
    assert describe("study_table", {"kind": "laterals", "sort": "kw"}) == "Reading laterals by kW"


def test_who_has_the_tool() -> None:
    assert "study_table" in SPECIALISTS["engineer"][1] and "study_table" in SUPERVISOR_TOOLS


# ---------------------------------------------------------------------------------------------- equipment
async def test_a_scenario_may_ask_for_equipment_the_feeder_does_not_use(
    ctx: ToolContext, service: Service
) -> None:
    library = await ctx.services.store.library()
    net = await ctx.services.networks.get(service.feeder)
    used = {d.equipment_id for d in net.devices}
    spare = next(e for e in library.items if e.type == EquipmentType.CABLE and e.id not in used)
    edit = {
        "op": "replace_conductor",
        "target": {"section": net.sections[0].id},
        "equipment_id": spare.id.lower(),
    }
    await execute(ctx, "what_if", {"scenario": {"edits": [edit]}})
    body = service.submitted[0]
    assert spare.id in {e["id"] for e in body["equipment"]}
    assert body["scenario"]["edits"][0]["equipment_id"] == spare.id  # written as the library writes it
    await execute(ctx, "what_if", {"scenario": {"edits": [edit]}, "compare_with": "st_a"})
    assert service.submitted[1]["compare_with"] == "st_a"


async def test_unknown_equipment_is_refused_with_the_closest_ids(ctx: ToolContext, service: Service) -> None:
    library = await ctx.services.store.library()
    known = next(e.id for e in library.items if e.type == EquipmentType.TRANSFORMER)
    edit = {"op": "replace_transformer", "device": "DT-1", "equipment_id": known + "_X"}
    r = await execute(ctx, "what_if", {"scenario": {"edits": [edit]}})
    assert "no transformer" in r["error"] and known in r["error"] and not service.submitted
    with pytest.raises(ValidationFailedError, match="search_equipment"):
        scenario_equipment(library, {"edits": [edit | {"equipment_id": "zzzz"}]})
    assert scenario_equipment(library, None) == set()
    assert scenario_equipment(library, {"edits": [{"op": "scale_load", "factor": 1.2}]}) == set()


# ---------------------------------------------------------------------------------------------- answers and cards
def test_answers_in_words() -> None:
    assert study_table.answer(table()) == "Transformers by loading on **F1**: DT-1 88.36 %, DT-2 86.49 %."
    text = study_table.answer(table(asked={"at_least": 80}))
    assert text.startswith("2 of 334 transformers on **F1** have loading at or above 80 %.")
    none = table([], asked={"at_least": 100}, range={"min": 20.4, "max": 88.36})
    assert study_table.answer(none).endswith("at or above 100 %. The highest is 88.36 %.")
    lost = table([], ids=["DT-9"], not_found=["DT-9"])
    assert study_table.answer(lost) == "No transformer named DT-9 on **F1**."
    for asked in ({}, {"at_least": 100}):
        empty = table([], total=0, matched=0, asked=asked)
        assert study_table.answer(empty) == "There are no transformers on **F1**."
    assert study_table.answer(table([])) == "No transformer on **F1** fits the question."
    back = table([{"id": "S7", "kw": -12.5}], kind="laterals", sort="kw", unit="kW", total=9)
    back["asked"] = {"at_most": -study_table.REVERSE_KW}
    assert study_table.answer(back).startswith(
        "1 of 9 laterals on **F1** carry power back towards the substation."
    )
    assert (
        study_table.answer(back | {"rows": []})
        == "No lateral on **F1** carries power back towards the substation."
    )
    change = table(
        [DTS[0] | {"before": 73.6, "change": 14.76}], case="change", level=0.1, scenario_name="+20 % load"
    )
    text = study_table.answer(change)
    assert "by change in loading" in text and "after **+20 % load**" in text and "14.76 %" in text
    assert "10 % load" in text


def test_card_of_the_rows() -> None:
    card = program("study_rows", table(matched=40))
    assert '"Rating (kVA)"' in card and '"DT-1"' in card and "2 of 40 shown" in card
    assert 'MapButton("Show DT-1 in schematic", "F1", "schematic", "transformer:DT-1")' in card
    # the ranked column is always on the card, whatever else has to go
    assert '"Losses (kW)"' in program("study_rows", table(sort="losses_kw", unit="kW"))
    # an element only the scenario has is not on the map
    new = [{"id": "scenario:load:0", "label": "New mill", "customer": "New mill", "kw": 450.0}]
    card = program("study_rows", table(new, kind="loads", sort="kw", unit="kW"))
    assert "New mill" in card and "MapButton" not in card
    assert "The highest is" in program(
        "study_rows", table([], asked={"at_least": 100}, range={"min": 1, "max": 88})
    )


def test_card_without_rows_is_plain_text() -> None:
    empty = program("study_rows", table([], total=0, matched=0))
    assert 'Callout("There are no transformers on F1.", "info")' in empty
    lost = program("study_rows", table([], ids=["DT-9"], not_found=["DT-9"]))
    assert 'Callout("No transformer named DT-9 on F1.", "info")' in lost
    below = program("study_rows", table([], asked={"at_least": 100}, range={"min": 1, "max": 88}))
    assert "**" not in below and '"ok")' in below


def what_if_result(**over: Any) -> dict[str, Any]:
    case = {"min_voltage_pu": 0.97, "max_voltage_pu": 1.0, "max_line_loading_pct": 74.0, "losses_kw": 70.0,
            "load_kw": 4600.0, "violations": 0, "source_pf": 0.98}  # fmt: skip
    return {
        "study_id": SID, "feeder": "F1", "status": "done", "study_types": ["powerflow"], "levels": [1.0],
        "limits": {"vmin_pu": 0.95, "vmax_pu": 1.05}, "summary": case, "base": case, "scenario": case, "delta": {},
        "by_level": {"1": {"base": case, "scenario": case}}, "violations": [], "violations_new": [],
        "violations_cleared": [], "recommendations": [], "overlays": {}, "assumptions": [],
        "engine": {"converged": True}, "resolved": [],
    } | over  # fmt: skip


def test_a_far_place_and_open_values_are_on_the_card() -> None:
    line = {"from_node": "N9", "length_m": 2490.8, "conductor": "default",
            "by_level": {"1": {"voltage_pu": 0.941, "loading_pct": 10.6}}}  # fmt: skip
    r = what_if_result(
        resolved=[{"index": 0, "op": "add_load", "summary": "500 kVA load", "place": "New mill", "distance_m": 2490.8,
                   "connection": line}],
        assumptions=[
            {"element": "scenario:0", "field": "pf", "value": 0.9, "reason": "no power factor was given"},
            {"element": "scenario:0", "field": "connection_line_m", "value": 2490.8, "reason": "far"},
            {"element": "equipment:C1", "field": "r0_x0_ohm_per_km", "value": [1, 2], "reason": "missing"},
        ],
        diagnostics={"warnings": ["set_source: kvll is not used"]},
    )  # fmt: skip
    card = program("study_result", r)
    assert "New mill is 2.49 km from the network: a straight new line from N9" in card
    assert next(x for x in card.splitlines() if "2.49 km" in x).endswith(
        '"warn")'
    )  # 0.941 pu is below the limit
    assert "Assumed for this scenario: power factor 0.9, new line of 2490.8 m." in card
    assert "Defaults used for missing data (1): r0_x0_ohm_per_km." in card
    assert "set_source: kvll is not used." in card
    d = study_digest(r)
    assert [a["field"] for a in d["scenario_defaults"]] == ["pf", "connection_line_m"]
    assert d["warnings"] == ["set_source: kvll is not used"] and d["summary"]["source_pf"] == 0.98


def test_sweep_and_comparison_are_on_the_card() -> None:
    rows = [{"value": v, "min_voltage_pu": 0.97, "max_voltage_pu": 1 + v / 1e5, "max_line_loading_pct": v / 50,
             "losses_kw": 60.0, "violations_new": {}} for v in (500.0, 2000.0, 10000.0)]  # fmt: skip
    sweep = {"edit": 0, "op": "add_der", "field": "kw", "unit": "kW", "rows": rows, "levels": [1.0],
             "first_break": {"STUDY-PF-003": 10000.0}, "titles": {"STUDY-PF-003": "Line overloaded"},
             "largest_without_new_violation": 2000.0}  # fmt: skip
    earlier = {"study_id": "st_a", "scenario_name": "2 MW PV", "same_network": False, "by_level": {
        "1": {"other": {"min_voltage_pu": 0.97, "losses_kw": 71.0}, "delta": {"losses_kw": -1.0}}}}  # fmt: skip
    r = what_if_result(
        details={"sweep": sweep}, compared_with=earlier, tables={"kinds": ["nodes"], "levels": [1.0]}
    )
    card = program("study_result", r)
    assert "kw stepped through 3 values" in card and '"10000 kW"' in card
    assert "Line overloaded at 10000 kW. Largest value tried without a new violation: 2000 kW" in card
    assert '"2 MW PV", "This scenario"' in card and '["Lowest voltage (pu)", 0.97, 0.97, "0"]' in card
    assert '["Losses (kW)", 71.0, 70.0, "-1"]' in card and "network has changed since 2 MW PV" in card
    d = study_digest(r)
    assert d["sweep"]["largest_without_new_violation"] == 2000.0 and "rows" not in d["sweep"]
    assert d["compared_with"]["by_level"]["1"]["delta"] == {"losses_kw": -1.0} and d["tables"] == ["nodes"]
    clean = what_if_result(details={"sweep": sweep | {"first_break": {}}})
    assert "No value tried breaks a new limit." in program("study_result", clean)


# ---------------------------------------------------------------------------------------------- without a model
@pytest.mark.parametrize(
    ("question", "args"),
    [
        ("Which transformer operates closest to capacity?", {"kind": "transformers", "sort": "loading_pct"}),
        ("How many transformers are above 80%?", {"kind": "transformers", "sort": "loading_pct", "at_least": 80.0}),
        ("Top 5 sections by losses", {"kind": "sections", "sort": "losses_kw", "top": 5}),
        ("Which feeder section contributes most to voltage drop?", {"kind": "sections", "sort": "drop_pct"}),
        ("Which bus has the minimum voltage under peak load?", {"kind": "nodes", "sort": "v_min_pu"}),
        ("Which bus has the maximum voltage under light load?",
         {"kind": "nodes", "sort": "v_max_pu", "order": "desc", "level": 0.1}),
        ("What loading occurs at minimum demand?", {"kind": "sections", "sort": "loading_pct", "level": 0.1}),
        ("Does any bus violate minimum voltage criteria?", {"kind": "nodes", "sort": "v_min_pu", "at_most": 0.95}),
        ("Which branches carry reverse power flow?",
         {"kind": "laterals", "sort": "kw", "order": "asc", "at_most": -study_table.REVERSE_KW}),
        ("What is the voltage at the end of each lateral?", {"kind": "laterals", "sort": "v_end_pu"}),
        ("Which customers contribute most reactive demand?", {"kind": "loads", "sort": "kvar"}),
        ("What is the loading of transformer DT-12?",
         {"kind": "transformers", "sort": "loading_pct", "ids": ["DT-12"]}),
        ("What is the voltage at N47?", {"kind": "nodes", "sort": "v_min_pu", "ids": ["N47"]}),
        ("How many customers are below 0.95 pu?", {"kind": "loads", "sort": "v_min_pu", "at_most": 0.95}),
    ],
)  # fmt: skip
def test_questions_about_elements(question: str, args: dict[str, Any]) -> None:
    assert _study_intent(question, question.lower()) == ("study_table", args)


@pytest.mark.parametrize(
    ("question", "study"),
    [
        ("What is the maximum allowable load before voltages violate limits?", "load_growth"),
        ("Which section becomes overloaded first?", "load_growth"),
        ("Which bus reaches voltage limits first due to PV?", "hosting_capacity"),
        ("How much solar can we connect?", "hosting_capacity"),
        ("Which fuses fail to clear the fault?", "protection_adequacy"),
    ],
)
def test_questions_that_need_a_study(question: str, study: str) -> None:
    assert _study_intent(question, question.lower()) == ("run_study", {"study_type": study})


@pytest.mark.parametrize(
    "text",
    [
        "add a transformer at each node with load 100 kW",
        "move the 5 highest loaded transformers to feeder B",
        "Which cables suit 2 MW of load?",
        "Why do transformers have losses?",
        "What is the voltage at FDR-11KV-900001?",
        "Which feeders have the highest losses?",
    ],
)
def test_other_sentences_are_left_alone(text: str) -> None:
    assert study_table.intent(text, text.lower()) is None


async def test_planner_answers_from_the_table(ctx: ToolContext, service: Service) -> None:
    reply = await RulePlanner().reply(ctx, "Which transformer has the highest loading?")
    assert reply.text == f"Transformers by loading on **{service.feeder}**: DT-1 88.36 %, DT-2 86.49 %."
    # "in that scenario" reads the what-if just run instead of solving today's network
    ctx.thread.entities["last_study"] = {"study_id": "st_w", "what_if": True}
    await RulePlanner().reply(ctx, "Which transformer has the highest loading in that scenario?")
    assert len(service.submitted) == 1 and service.queries[-1][0] == "GET /studies/st_w/elements"


async def test_without_the_service_the_built_in_load_flow_answers(ctx: ToolContext) -> None:
    ctx.services.settings.study_url = None
    feeder = (await ctx.services.hierarchy.get()).feeders[0].code
    ctx.thread.entities["active_feeder"] = feeder
    reply = await RulePlanner().reply(ctx, "Which section has the highest loading?")
    assert "GRIDWRIGHT_STUDY_URL" not in reply.text and feeder in reply.text
    reply = await RulePlanner().reply(ctx, "Which bus has the lowest voltage?")
    assert "GRIDWRIGHT_STUDY_URL" in reply.text
