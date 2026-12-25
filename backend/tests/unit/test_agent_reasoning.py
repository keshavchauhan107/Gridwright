"""The chat shows why the agent acts: its words before tool calls and the provider's reasoning become "thinking"
steps next to the tool steps, and web searches list their sources."""

from __future__ import annotations

from typing import Any

from gridwright.agents.narrate import summarise
from gridwright.llm.gateway import LLMGateway, LLMResponse, ScriptedLLM, ToolCall, split_reasoning
from gridwright.services.container import Services
from tests.unit.test_agents import chat_service


class TestSplitReasoning:
    def test_openrouter_reasoning_field(self) -> None:
        assert split_reasoning("Answer", {"reasoning": " I should look it up. "}) == (
            "Answer",
            "I should look it up.",
        )

    def test_reasoning_content_and_think_tags(self) -> None:
        content, reasoning = split_reasoning(
            "<think>Need the regulator's figure.</think>\nThere are 7.9 million consumers.",
            {"reasoning_content": "First pass."},
        )
        assert content == "There are 7.9 million consumers."
        assert reasoning == "First pass.\n\nNeed the regulator's figure."

    def test_unclosed_think_tag_and_summaries(self) -> None:
        assert split_reasoning("<think>still thinking", {}) == ("", "still thinking")
        details = {"reasoning_details": [{"type": "reasoning.summary", "summary": "Check the DISCOM list."}]}
        assert split_reasoning("ok", details) == ("ok", "Check the DISCOM list.")

    def test_parse_keeps_reasoning_out_of_the_answer(self) -> None:
        r = LLMGateway._parse(
            {
                "model": "m",
                "choices": [
                    {"message": {"content": "Hello", "reasoning": "Greet back."}, "finish_reason": "stop"}
                ],
            }
        )
        assert (r.content, r.reasoning) == ("Hello", "Greet back.")
        assert "Greet back" not in str(r.as_message())  # reasoning is never sent back to the model


class TestThinkingSteps:
    async def test_words_before_a_tool_call_become_a_thinking_step(
        self, services: Services, tmp_path: Any
    ) -> None:
        llm = ScriptedLLM(
            [
                LLMResponse(
                    content="Looking up the hierarchy first, since the question is about substations.\nThen I answer.",
                    reasoning="The user asks for counts.",
                    tool_calls=[ToolCall(id="c1", name="hierarchy_search", arguments={"query": "RVSD"})],
                ),
                LLMResponse(content="Here is the answer.", reasoning="Enough data now."),
            ]
        )
        r = await chat_service(services, llm, tmp_path).send(None, "How many substations are there?")
        steps = r["message"]["steps"]
        assert [s["tool"] for s in steps] == ["thinking", "hierarchy_search", "thinking"]
        first = steps[0]
        assert first["title"] == "Looking up the hierarchy first, since the question is about substations."
        assert first["details"] == ["Then I answer.", "The user asks for counts."]
        assert steps[2]["title"] == "Enough data now."
        assert r["message"]["content"] == "Here is the answer."  # the final words stay the answer, not a step
        live = [e for e in r["events"] if e["type"] == "tool" and e.get("tool") == "thinking"]
        assert len(live) == 2  # shown in the running turn too

    async def test_no_words_no_thinking_step(self, services: Services, tmp_path: Any) -> None:
        llm = ScriptedLLM(
            [
                LLMResponse(tool_calls=[ToolCall(id="c1", name="hierarchy_overview", arguments={})]),
                LLMResponse(content="Done."),
            ]
        )
        r = await chat_service(services, llm, tmp_path).send(None, "overview")
        assert [s["tool"] for s in r["message"]["steps"]] == ["hierarchy_overview"]


class TestWebSearchSummary:
    def test_names_the_service_and_sites(self) -> None:
        out = {
            "provider": "tavily",
            "results": [
                {"url": "https://www.uhbvn.org.in/a"},
                {"url": "https://dhbvn.org.in/b"},
                {"url": "https://uhbvn.org.in/c"},
                {"url": "https://herc.gov.in/d"},
                {"url": "https://news.example/e"},
            ],
        }
        assert summarise("web_search", out) == (
            "5 results via Tavily from uhbvn.org.in, dhbvn.org.in, herc.gov.in and more"
        )
        assert summarise("web_search", {"provider": "tavily", "results": []}) == "0 results via Tavily"
