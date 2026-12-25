"""Tier 2 of the voice router: a small LLM picks a catalogue command for words the patterns do not match, and the
Tier 1 resolvers check what it picked."""

from __future__ import annotations

import json
from typing import Any

from gridwright.core.errors import DependencyUnavailableError
from gridwright.llm.gateway import LLMResponse, ScriptedLLM
from gridwright.services.container import Services
from gridwright.voice.catalogue import builtin_catalogue
from gridwright.voice.intent import IntentModel
from gridwright.voice.router import VoiceRouter
from gridwright.voice.runtime import VoiceRuntime
from gridwright.voice.slots import FeederIndex
from tests.unit.test_voice_router import FEEDERS, SCREEN


def _answer(command: str, slots: dict[str, Any] | None = None, reason: str = "") -> LLMResponse:
    return LLMResponse(content=json.dumps({"command": command, "slots": slots or {}, "reason": reason}))


def _intent(*answers: Any) -> tuple[IntentModel, VoiceRouter, ScriptedLLM]:
    llm = ScriptedLLM(list(answers))
    router = VoiceRouter(builtin_catalogue(), FeederIndex.build(FEEDERS))
    return IntentModel(llm, router.catalogue), router, llm


async def _pick(text: str, *answers: Any) -> Any:
    intent, router, _ = _intent(*answers)
    return await intent.pick(text, SCREEN, router.env(SCREEN))


class TestPick:
    async def test_unmatched_wording_becomes_a_catalogue_command(self) -> None:
        intent, router, llm = _intent(_answer("panel.close", {"panel": "chat"}, "close the chat panel"))
        assert router.route("get rid of the chatbot panel", SCREEN).tier == 3  # Tier 1 does not match it
        d = await intent.pick("get rid of the chatbot panel", SCREEN, router.env(SCREEN))
        assert (d.kind, d.tier, d.command_id) == ("ui", 2, "panel.close")
        assert d.actions == [
            {"type": "close_panel", "panel": "chat"}
        ]  # the catalogue's action, not the model's
        assert d.say == "Closed chat"
        sent = llm.calls[0]
        assert "panel.close (ui)" in sent[0]["content"] and "map_toolbar" in sent[0]["content"]
        assert "Screen:" in sent[1]["content"] and "Said: get rid of the chatbot panel" in sent[1]["content"]

    async def test_slot_words_go_through_the_tier1_resolvers(self) -> None:
        d = await _pick(
            "take me to ashbrook eighty two sixty one",
            _answer("feeder.open", {"feeder": "ashbrook 8261"}),
        )
        assert d.command_id == "feeder.open" and d.actions == [
            {"type": "focus_feeder", "feeder": "ASHB_11KV_008261"}
        ]
        assert d.say == "Opening ASHBROOK 8261"

    async def test_feeder_or_active_left_out_is_the_feeder_on_screen(self) -> None:
        d = await _pick("give me the voltages situation", _answer("study.load_flow"))
        assert d.kind == "chat" and d.chat_text == "Run a load flow on feeder RVSD-11KV-000001"
        assert d.model == "builtin::planner"  # still the deterministic planner once the command is picked

    async def test_invented_values_send_the_sentence_to_the_chat(self) -> None:
        assert await _pick("open feeder meadow", _answer("feeder.open", {"feeder": "MEADOW 1234"})) is None
        assert await _pick("close the widget", _answer("panel.close", {"panel": "widget_bar"})) is None
        assert await _pick("do the thing", _answer("panel.close")) is None  # a required slot left out

    async def test_approvals_are_never_picked(self) -> None:
        intent, _, _ = _intent()
        assert "control.confirm" not in intent.system and "control.reject" not in intent.system
        assert await _pick("sure go for it mate", _answer("control.confirm")) is None

    async def test_chat_none_and_failures(self) -> None:
        assert await _pick("draw a feeder to Elm Grove with 20 DTs", _answer("chat")) is None
        d = await _pick("no I was talking to Ravi", _answer("none"))
        assert (d.kind, d.tier) == ("none", 2)

        def down(messages: Any, tools: Any) -> LLMResponse:
            raise DependencyUnavailableError("all keys failed")

        assert await _pick("hide the chatbot", down) is None
        assert await _pick("hide the chatbot", LLMResponse(content="sure thing")) is None
        assert await _pick("hide the chatbot", _answer("no.such_command")) is None

    async def test_long_requests_skip_tier2(self) -> None:
        intent, router, llm = _intent(_answer("panel.close", {"panel": "chat"}))
        long = "please create a new feeder " + "with many transformers " * 10
        assert await intent.pick(long, SCREEN, router.env(SCREEN)) is None and not llm.calls


class TestRuntime:
    async def test_tier2_runs_only_when_tier1_misses_and_is_gated(self, services: Services) -> None:
        llm = ScriptedLLM([_answer("panel.close", {"panel": "chat"}), _answer("control.stop")])
        services.extras["llm"] = llm
        runtime = VoiceRuntime(services)
        runtime.router.feeders = FeederIndex.build(FEEDERS)
        runtime._loaded_at = 1e18  # the index is fresh: no hierarchy load in this test

        assert (await runtime.route("close the chat", SCREEN)).tier == 1  # Tier 1 matched: no model call
        assert not llm.calls
        d = await runtime.route("make the chatbot go away", SCREEN)
        assert (d.tier, d.command_id) == (2, "panel.close") and len(llm.calls) == 1
        # a Tier 2 control on an unreliable final is downgraded, like a Tier 1 one
        gated = await runtime.route("halt everything right away", SCREEN, avg_logprob=-2.0)
        assert gated.kind == "none" and gated.low_confidence and gated.command_id == "control.stop"

    async def test_off_or_without_llm_stays_tier3(self, services: Services) -> None:
        runtime = VoiceRuntime(services)
        runtime._loaded_at = 1e18
        assert (await runtime.route("make the chatbot go away", SCREEN)).tier == 3  # no LLM configured
        services.extras["llm"] = ScriptedLLM([_answer("panel.close", {"panel": "chat"})])
        services.settings = services.settings.model_copy(update={"voice_intent_model": False})
        assert (await runtime.route("make the chatbot go away", SCREEN)).tier == 3
