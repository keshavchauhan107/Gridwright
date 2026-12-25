from __future__ import annotations

from typing import Any

import pytest

from gridwright.agents.scope import check_scope, obviously_in_scope
from gridwright.core.errors import DependencyUnavailableError
from gridwright.llm.gateway import LLMResponse, ScriptedLLM
from gridwright.services.container import Services
from tests.unit.test_agents import chat_service


def _guarded(services: Services, mode: str = "classifier") -> Services:
    services.settings = services.settings.model_copy(update={"scope_guard": mode})
    return services


class TestKeywords:
    @pytest.mark.parametrize(
        "text",
        [
            "/features",
            "Create a feeder from RIVERSIDE GRID with 30 DTs",
            "what is the voltage drop on this feeder",
            "how many DISCOMs are in Haryana",
            "size a 630 kVA transformer",
            "explain SAIDI",
        ],
    )
    def test_domain_questions_skip_the_classifier(self, text: str) -> None:
        assert obviously_in_scope(text)

    @pytest.mark.parametrize(
        "text",
        ["what is binary search", "what is the power set of a set", "current president of France", "hi"],
    )
    def test_other_questions_go_to_the_classifier(self, text: str) -> None:
        assert not obviously_in_scope(text)


class TestCheckScope:
    async def test_classifier_decides_and_sees_the_conversation(self) -> None:
        llm = ScriptedLLM(
            [LLMResponse(content='{"in_scope": false, "reason": "general programming question"}')]
        )
        decision = await check_scope(
            llm,
            [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "Hello!"},
             {"role": "user", "content": "what is binary search"}],
        )  # fmt: skip
        assert (decision.in_scope, decision.checked_by) == (False, "classifier")
        assert decision.reason == "general programming question"
        sent = llm.calls[0]
        assert "electricity distribution" in sent[0]["content"]
        assert (
            "assistant: Hello!" in sent[1]["content"]
            and "Message: what is binary search" in sent[1]["content"]
        )

    async def test_domain_words_need_no_model_call(self) -> None:
        llm = ScriptedLLM([])
        decision = await check_scope(llm, [{"role": "user", "content": "validate feeder RVSD-11KV-000001"}])
        assert decision.checked_by == "keywords" and not llm.calls

    async def test_fails_open_when_the_classifier_is_unavailable(self) -> None:
        def down(messages: Any, tools: Any) -> LLMResponse:
            raise DependencyUnavailableError("all keys failed")

        decision = await check_scope(
            ScriptedLLM([down]), [{"role": "user", "content": "what is binary search"}]
        )
        assert decision.in_scope and decision.checked_by == "unavailable"

    async def test_unreadable_answer_fails_open(self) -> None:
        decision = await check_scope(
            ScriptedLLM([LLMResponse(content="sure!")]), [{"role": "user", "content": "tell me a joke"}]
        )
        assert decision.in_scope and decision.checked_by == "unavailable"


class TestChat:
    async def test_out_of_scope_question_is_declined_without_running_the_agents(
        self, services: Services, tmp_path: Any
    ) -> None:
        llm = ScriptedLLM(
            [LLMResponse(content='{"in_scope": false, "reason": "general programming question"}')]
        )
        r = await chat_service(_guarded(services), llm, tmp_path).send(None, "what is binary search")
        message = r["message"]
        assert message["content"].startswith("I can only help with electricity distribution")
        assert [s["tool"] for s in message["steps"]] == ["scope_check"]
        assert message["steps"][0]["summary"] == "Outside the scope: general programming question"
        assert len(llm.calls) == 1  # the classifier only: the supervisor never ran

    async def test_in_scope_question_reaches_the_supervisor_with_the_scope_rule(
        self, services: Services, tmp_path: Any
    ) -> None:
        llm = ScriptedLLM(
            [
                LLMResponse(content='{"in_scope": true, "reason": "greeting follow-up"}'),
                LLMResponse(content="Glad to help."),
            ]
        )
        r = await chat_service(_guarded(services), llm, tmp_path).send(None, "thanks, that was useful")
        assert r["message"]["content"] == "Glad to help."
        supervisor_prompt = llm.calls[1][0]["content"]
        assert "Scope: you answer only questions about" in supervisor_prompt

    async def test_prompt_mode_keeps_the_rule_without_the_classifier(
        self, services: Services, tmp_path: Any
    ) -> None:
        llm = ScriptedLLM([LLMResponse(content="I can only help with the power sector.")])
        await chat_service(_guarded(services, "prompt"), llm, tmp_path).send(None, "what is binary search")
        assert len(llm.calls) == 1 and "Scope: you answer only" in llm.calls[0][0]["content"]

    async def test_off_mode_has_no_rule(self, services: Services, tmp_path: Any) -> None:
        llm = ScriptedLLM([LLMResponse(content="Binary search halves the range.")])
        await chat_service(_guarded(services, "off"), llm, tmp_path).send(None, "what is binary search")
        assert "Scope:" not in llm.calls[0][0]["content"]
