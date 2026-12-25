"""The chat's model picker: the gateway's model list and per-turn ordering, and follow-up suggestions."""

from __future__ import annotations

from typing import Any

from gridwright.agents.followups import suggest
from gridwright.agents.narrate import summarise
from gridwright.llm.gateway import PREFERRED_MODEL, LLMGateway, Provider


def _gateway() -> LLMGateway:
    gw = LLMGateway.__new__(LLMGateway)
    roles = lambda planner, fast: {"planner": planner, "fast": fast, "vision": ["v1"]}  # noqa: E731
    gw.providers = [
        Provider("local", None, None, roles(["qwen"], ["qwen"])),  # type: ignore[arg-type]
        Provider("gemini", None, None, roles(["g-pro", "g-flash"], ["g-flash"])),  # type: ignore[arg-type]
    ]
    return gw


def _order(gw: LLMGateway, role: Any = "planner") -> list[tuple[str, list[str]]]:
    return [(p.name, m) for p, m in gw._ordered(role)]


def test_available_models_lists_each_provider_model_once() -> None:
    ids = [m["id"] for m in _gateway().available_models()]
    assert ids == ["local::qwen", "gemini::g-pro", "gemini::g-flash"]
    assert _gateway().available_models()[1]["provider_label"] == "Google Gemini"


def test_auto_keeps_the_configured_order() -> None:
    assert _order(_gateway()) == [("local", ["qwen"]), ("gemini", ["g-pro", "g-flash"])]


def test_a_picked_model_goes_first_and_the_rest_remain_as_fallback() -> None:
    token = PREFERRED_MODEL.set("gemini::g-flash")
    try:
        assert _order(_gateway()) == [("gemini", ["g-flash", "g-pro"]), ("local", ["qwen"])]
        assert _order(_gateway(), "vision")[0][0] == "local"  # photos keep the vision order
    finally:
        PREFERRED_MODEL.reset(token)


def test_unknown_pick_falls_back_to_auto() -> None:
    token = PREFERRED_MODEL.set("nowhere::x")
    try:
        assert _order(_gateway())[0][0] == "local"
    finally:
        PREFERRED_MODEL.reset(token)


def test_follow_ups_follow_the_last_tool_and_name_the_feeder() -> None:
    steps = [{"tool": "run_load_flow", "status": "done", "summary": "Converged"}]
    out = suggest("Run load flow on FDR-11KV-900001", steps)
    assert len(out) == 3
    assert all("FDR-11KV-900001" in s for s in out)
    assert out[0].startswith("Which lines are overloaded")


def test_follow_ups_never_repeat_the_question() -> None:
    out = suggest("List the feeders", [])
    assert "List the feeders" not in out and out


def test_specialist_summary_is_plain_text() -> None:
    text = summarise(
        "delegate",
        {"agent": "validator", "report": "Load flow for **FDR-1** done. ### Key\n* **Total:** 1 MW"},
    )
    assert "*" not in text and "#" not in text
    assert text.startswith("Load flow for FDR-1 done.")


def test_why_no_llm_names_each_provider_briefly() -> None:
    from gridwright.agents.service import why_no_llm

    msg = (
        "All LLM providers failed: local: transport error: ConnectError All connection attempts failed | "
        "gemini: every planner model is rate limited | openrouter: HTTP 402: credits | "
        "huggingface: no attempt made | openrouter (shortened): HTTP 402"
    )
    assert (
        why_no_llm(msg)
        == "Local server not reachable · Gemini rate-limited · OpenRouter out of credit · Hugging Face skipped"
    )


async def test_an_unreachable_provider_is_skipped_on_the_next_call() -> None:
    from gridwright.core.errors import DependencyUnavailableError

    calls: list[str] = []

    gw = _gateway()
    gw.providers = gw.providers[:1]
    gw._unreachable = {}
    gw._skip_unreachable_s = 60.0

    async def complete(provider: Any, request: Any, chosen: Any, on_text: Any, **kw: Any) -> Any:
        calls.append(provider.name)
        raise DependencyUnavailableError(
            "All local LLM keys failed: transport error: ConnectError All connection attempts failed"
        )

    gw._complete = complete  # type: ignore[method-assign]
    gw.usage_sink = None
    from types import SimpleNamespace

    gw.settings = SimpleNamespace(llm_temperature=0.2, llm_max_tokens=256)  # type: ignore[assignment]
    for _ in range(2):
        try:
            await gw.chat([{"role": "user", "content": "hi"}])
        except DependencyUnavailableError as exc:
            last = str(exc)
    assert calls == ["local"]  # the second call did not wait for it again
    assert "unreachable, skipped" in last
