from __future__ import annotations

from typing import Any

from gridwright.agents.genui import UiBuilder, lit, split_fenced, system_prompt
from gridwright.agents.prompts import SUPERVISOR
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
    async def test_rule_planner_answers_carry_cards(self, services: Services, tmp_path: Any) -> None:
        chat = chat_service(services, tmp_path=tmp_path)
        r = await chat.send(None, "validate RVSD-11KV-000001")
        (program,) = r["message"]["ui"]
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
