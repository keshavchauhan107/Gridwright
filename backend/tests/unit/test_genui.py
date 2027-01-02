from __future__ import annotations

from typing import Any

import pytest

from gridwright.agents.genui import UiBuilder, lit, split_fenced, system_prompt
from gridwright.agents.narrate import summarise
from gridwright.agents.prompts import SUPERVISOR
from gridwright.analysis.loadflow import LoadFlowResult
from gridwright.llm.gateway import LLMResponse, ScriptedLLM, tool_call
from gridwright.services.container import Services
from tests.unit.test_agents import chat_service


class TestOpenUiLang:
    def test_literals(self) -> None:
        assert lit('say "hi" \\ ·') == '"say \\"hi\\" \\\\ ·"'
        assert lit([1, 2.5, True, None]) == "[1, 2.5, true, null]"
        assert lit({"label": "DTs", "value": 5, "unit": None}) == '{label: "DTs", value: 5}'

    def test_program_drops_trailing_none_and_keeps_latest_block_per_key(self) -> None:
        ui = UiBuilder()
        ui.block("a", ui.node("Callout", "first", None))
        ui.block("a", ui.node("Callout", "second"))
        ui.feeder_form()
        program = ui.program()
        assert program is not None
        lines = program.splitlines()
        assert lines[0] == "root = Stack([gp2, gp3])"
        assert 'gp2 = Callout("second")' in lines and "gp3 = FeederForm()" in lines
        assert not any("first" in line for line in lines)

    def test_empty_and_failed_tools_give_no_ui(self) -> None:
        ui = UiBuilder()
        ui.from_tool("validate_feeder", {"error": "No feeder matches 'X'"})
        ui.from_tool("write_todos", {"todos": []})
        assert ui.program() is None

    def test_split_fenced(self) -> None:
        text, programs = split_fenced(
            'Here you go.\n\n```openui-lang\nroot = Stack([c])\nc = Callout("x")\n```\n\nAnything else?'
        )
        assert programs == ['root = Stack([c])\nc = Callout("x")']
        assert "openui" not in text and text.startswith("Here you go.") and text.endswith("Anything else?")

    def test_supervisor_prompt_includes_component_library(self) -> None:
        assert "FeederForm(substation?: string" in system_prompt()
        assert "Findings(" in SUPERVISOR


class TestChatUi:
    @pytest.mark.parametrize(
        ("kw", "display", "unit"),
        [(0.0, "0.0", "kW"), (0.000004, "0.004", "W"), (0.006618, "6.618", "W"), (1.234, "1.234", "kW")],
    )
    def test_load_flow_card_and_export(self, kw: float, display: str, unit: str) -> None:
        flow = LoadFlowResult(
            converged=True,
            iterations=2,
            base_kv_ll=11,
            current_a={"S": {"A": 3.91}},
            losses_kw=kw,
            load_kw=75,
        )
        result = {"feeder": "F1", "has_map": False, **flow.summary()}
        assert result["losses_kw"] == kw
        assert result["max_current_a"] == 3.9
        step = summarise("run_load_flow", result)
        assert "3.9 A" in step and f"{float(display):g} {unit}" in step
        ui = UiBuilder()
        ui.from_tool("run_load_flow", result)
        program = ui.program() or ""
        assert f'label: "Losses", value: {display}, unit: "{unit}"' in program
        assert 'label: "Max current", value: 3.9, unit: "A"' in program
        assert 'MapButton("Show schematic", "F1", "schematic")' in program

    async def test_schematic_actions_and_losses(self, services: Services, tmp_path: Any) -> None:
        chat = chat_service(services, tmp_path=tmp_path)
        r = await chat.send(
            None, "create a connectivity only feeder from RIVERSIDE GRID with 6 DTs named E2E TWO"
        )
        for prompt in (None, "validate it", "run load flow"):
            if prompt:
                r = await chat.send(r["thread_id"], prompt)
            program = r["message"]["ui"][0]
            assert 'MapButton("Show schematic"' in program and "Show on map" not in program
        assert "3.9 A" in r["message"]["content"]
        assert "6.618 W" in r["message"]["content"]

    async def test_rule_planner_answers_carry_cards(self, services: Services, tmp_path: Any) -> None:
        chat = chat_service(services, tmp_path=tmp_path)
        r = await chat.send(None, "validate RVSD-11KV-000001")
        (program,) = r["message"]["ui"]
        assert 'MapButton("Show on map", "RVSD-11KV-000001", "geo")' in program
        assert (
            program.startswith("root = Stack([")
            and "Findings(" in program
            and "Validation · RVSD-11KV-000001" in program
        )

        r = await chat.send(None, "list feeders of RIVERSIDE GRID")
        assert 'Table(["Feeder", "Name", "DTs", "kVA", "km"]' in r["message"]["ui"][0]

        r = await chat.send(None, "hello")
        assert "FeederForm()" in r["message"]["ui"][0]

    async def test_llm_block_is_moved_out_of_the_text(self, services: Services, tmp_path: Any) -> None:
        llm = ScriptedLLM(
            [
                tool_call("feeder_summary", feeder="RVSD-11KV-000001"),
                LLMResponse(
                    content='Summary below.\n```openui-lang\nroot = Stack([c])\nc = Callout("Looks fine", "ok")\n```'
                ),
            ]
        )
        chat = chat_service(services, llm, tmp_path)
        r = await chat.send(None, "summarise RVSD-11KV-000001")
        message = r["message"]
        assert message["content"] == "Summary below."
        assert len(message["ui"]) == 2  # the tool card, then the model's own block
        assert "Metrics(" in message["ui"][0] and message["ui"][1].endswith('Callout("Looks fine", "ok")')
