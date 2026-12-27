"""V4.1 (docs/voice-agent.md section 10): the voice role, reasoning per role, free models only, the free-model
allowance, request shaping from the capability registry, and OpenRouter's 429 / 402 answers."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.llm.allowance import ALLOWANCE_PREFIX, FreeAllowance, FreeAllowanceError
from gridwright.llm.capabilities import (
    CapabilityRegistry,
    ModelCapabilities,
    is_free_model,
    media_kinds,
    strip_media,
)
from gridwright.llm.gateway import PREFERRED_MODEL, LLMGateway

OMNI = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
VL = "nvidia/nemotron-3.5-super-vl:free"
LIGHT = "nvidia/nemotron-3.5-lightning:free"
PAID = "~anthropic/claude-sonnet-latest"

MODELS_API = {
    "data": [
        {
            "id": OMNI,
            "architecture": {"input_modalities": ["text", "audio", "image", "video"]},
            "supported_parameters": ["tools", "tool_choice", "reasoning"],
            "pricing": {"prompt": "0", "completion": "0"},
            "context_length": 256000,
        },
        {
            "id": VL,
            "architecture": {"input_modalities": ["text", "image", "video"]},
            "supported_parameters": ["tools", "response_format", "structured_outputs", "reasoning"],
            "pricing": {"prompt": "0", "completion": "0"},
        },
        {
            "id": LIGHT,
            "architecture": {"input_modalities": ["text"]},
            "supported_parameters": ["tools", "reasoning"],
            "pricing": {"prompt": "0", "completion": "0"},
        },
        {
            "id": PAID,
            "architecture": {"input_modalities": ["text", "image"]},
            "supported_parameters": ["tools", "response_format"],
            "pricing": {"prompt": "0.000003", "completion": "0.000015"},
        },
    ]
}

AUDIO_MESSAGE = {
    "role": "user",
    "content": [
        {"type": "text", "text": "Screen: {}"},
        {"type": "input_audio", "input_audio": {"data": "UklGRg==", "format": "wav"}},
    ],
}


def _ok(model: str, content: str = "ok") -> httpx.Response:
    return httpx.Response(200, json={"model": model, "choices": [{"message": {"content": content}}]})


def _settings(test_settings: Settings, **kw: object) -> Settings:
    return test_settings.model_copy(
        update={
            "openrouter_api_keys": [SecretStr("key-aaaa")],
            "llm_provider_order": ["openrouter", "local", "gemini", "huggingface"],
            "llm_free_models": [],
            "llm_free_models_vision": [],
            "llm_max_retries": 3,
            **kw,
        }
    )


class Recorder:
    """A fake OpenRouter: records each chat request body and answers with ``reply`` (a body -> response)."""

    def __init__(self, reply: Any = None) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.reply = reply or (lambda body: _ok(body["model"]))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        return self.reply(body)


# --- capability registry -------------------------------------------------------------------------------------


class TestCapabilities:
    def test_models_api_entries_are_read(self) -> None:
        reg = CapabilityRegistry(None)
        reg.load(MODELS_API)
        omni = reg.get(OMNI)
        assert omni == ModelCapabilities(
            id=OMNI,
            inputs=frozenset({"text", "audio", "image", "video"}),
            tools=True,
            json_schema=False,
            reasoning=True,
            free=True,
            context_length=256000,
        )
        assert reg.accepts(OMNI, "audio") is True and reg.accepts(LIGHT, "audio") is False
        assert reg.supports_json(VL) is True and reg.supports_json(OMNI) is False
        assert reg.get(PAID) is not None and not reg.get(PAID).free  # type: ignore[union-attr]
        assert reg.accepts("someone/unknown", "audio") is None  # unknown = permissive

    def test_free_model_ids(self) -> None:
        assert is_free_model(OMNI) and is_free_model("openrouter/free")
        assert not is_free_model(PAID) and not is_free_model("gemini-3.8-flash")

    def test_media_kinds_and_strip_media(self) -> None:
        image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}
        video = {"type": "video_url", "video_url": {"url": "data:video/mp4;base64,AA"}}
        messages = [
            {"role": "system", "content": "s"},
            {**AUDIO_MESSAGE},
            {"role": "user", "content": [image, video]},
        ]
        assert media_kinds(messages) == {"audio", "image", "video"}
        stripped = strip_media(messages, {"audio", "video"})
        assert media_kinds(stripped) == {"image"}
        assert stripped[1]["content"] == [{"type": "text", "text": "Screen: {}"}]  # text kept
        assert messages[1]["content"][1]["type"] == "input_audio"  # the original is not changed
        assert strip_media([{"role": "user", "content": [video]}], {"video"})[0]["content"] == ""

    async def test_refresh_caches_and_reloads(self, tmp_path) -> None:  # type: ignore[no-untyped-def]
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            assert "Authorization" not in request.headers  # the public list: no key is sent
            return httpx.Response(200, json=MODELS_API)

        cache = tmp_path / "llm-models.json"
        reg = CapabilityRegistry(
            cache, transport=httpx.MockTransport(handler), base_url="https://or.test/api/v1"
        )
        assert reg.stale()
        assert await reg.refresh_if_stale() is True
        assert seen == ["https://or.test/api/v1/models"]
        assert not reg.stale() and await reg.refresh_if_stale() is False  # fresh: no second request
        again = CapabilityRegistry(cache)  # a restart reads the cache
        assert again.accepts(OMNI, "audio") is True and not again.stale()

    async def test_failed_refresh_keeps_the_old_list_and_ttl_zero_never_reads(self, tmp_path) -> None:  # type: ignore[no-untyped-def]
        reg = CapabilityRegistry(None, transport=httpx.MockTransport(lambda r: httpx.Response(503)))
        reg.load(MODELS_API, fetched_at=1.0)  # loaded long ago: stale
        assert await reg.refresh_if_stale() is False
        assert reg.accepts(OMNI, "audio") is True
        never = CapabilityRegistry(
            None, ttl_hours=0, transport=httpx.MockTransport(lambda r: pytest.fail("read"))
        )
        assert not never.stale() and await never.refresh() is False


# --- free-model allowance ------------------------------------------------------------------------------------


class Clock:
    def __init__(self, now: float = 1_767_225_600.0) -> None:  # 2026-01-01 00:00 UTC
        self.now = now

    def __call__(self) -> float:
        return self.now


class TestAllowance:
    def test_minute_window(self) -> None:
        clock = Clock()
        allowance = FreeAllowance(rpm=2, rpd=0, clock=clock)
        assert allowance.wait() == 0
        allowance.take()
        clock.now += 10
        allowance.take()
        assert allowance.wait() == pytest.approx(50)  # the first request leaves the window at +60 s
        clock.now += 50
        assert allowance.wait() == 0
        assert allowance.explain(12.0).startswith(f"{ALLOWANCE_PREFIX} of 2 requests a minute")

    def test_day_count_resets_at_utc_midnight(self) -> None:
        clock = Clock(1_767_225_600.0 + 86400 - 100)  # 100 s before midnight UTC
        allowance = FreeAllowance(rpm=0, rpd=2, clock=clock)
        allowance.take()
        allowance.take()
        assert allowance.wait() is None and allowance.stats()["free_used_up"] is True
        assert "resets at 00:00 UTC" in allowance.explain(None)
        clock.now += 200  # the next UTC day
        assert allowance.wait() == 0 and allowance.stats()["free_today"] == 0

    def test_openrouter_limits_mark_the_allowance(self) -> None:
        clock = Clock()
        allowance = FreeAllowance(rpm=18, rpd=1000, clock=clock)
        allowance.use_up_today()
        assert allowance.wait() is None
        clock.now += 86400
        assert allowance.wait() == 0
        allowance.block_for(30)
        assert allowance.wait() == pytest.approx(30)


# --- gateway --------------------------------------------------------------------------------------------------


class TestVoiceRoleAndReasoning:
    async def test_voice_role_uses_its_model_with_reasoning_off(self, test_settings: Settings) -> None:
        rec = Recorder()
        gw = LLMGateway(
            _settings(test_settings, llm_fallback_models=[LIGHT]), transport=httpx.MockTransport(rec)
        )
        await gw.chat([{"role": "user", "content": "zoom in"}], role="voice")
        await gw.chat([{"role": "user", "content": "plan"}], role="planner")
        voice, planner = rec.bodies
        assert voice["model"] == test_settings.llm_model_voice == OMNI
        assert voice["models"] == [OMNI, LIGHT]
        assert voice["reasoning"] == {"enabled": False}  # GRIDWRIGHT_LLM_REASONING_VOICE default
        assert "reasoning" not in planner  # None = the model's default
        await gw.close()

    async def test_pictures_go_to_their_own_models_alone(self, test_settings: Settings) -> None:
        """The general fallbacks are left out: one that hangs on a picture would hold up the others."""
        rec = Recorder()
        four = [VL, OMNI, PAID, LIGHT]
        settings = _settings(test_settings, llm_models_voice_look=four, llm_fallback_models=[LIGHT])
        gw = LLMGateway(settings, transport=httpx.MockTransport(rec))
        await gw.chat([{"role": "user", "content": "x"}], role="voice_look")
        assert rec.bodies[0]["models"] == [VL, OMNI, PAID]  # three at most
        assert rec.bodies[0]["reasoning"] == {"enabled": False}
        await gw.close()
        free = LLMGateway(
            settings.model_copy(update={"llm_free_only": True}), transport=httpx.MockTransport(rec)
        )
        await free.chat([{"role": "user", "content": "x"}], role="voice_look")
        assert rec.bodies[1]["models"] == [VL, OMNI, LIGHT]
        await free.close()
        none = LLMGateway(
            _settings(test_settings, llm_models_voice_look=[]), transport=httpx.MockTransport(rec)
        )
        assert none.accepts("voice_look", "image") is False  # then the agent asks for no picture
        await none.close()

    async def test_a_picked_chat_model_does_not_change_the_voice_model(self, test_settings: Settings) -> None:
        rec = Recorder()
        gw = LLMGateway(_settings(test_settings), transport=httpx.MockTransport(rec))
        token = PREFERRED_MODEL.set(f"openrouter::{test_settings.llm_model_fast}")
        try:
            await gw.chat([{"role": "user", "content": "x"}], role="voice")
        finally:
            PREFERRED_MODEL.reset(token)
        assert rec.bodies[0]["model"] == OMNI
        await gw.close()

    async def test_mandatory_reasoning_is_retried_without_the_setting_and_remembered(
        self, test_settings: Settings
    ) -> None:
        def reply(body: dict[str, Any]) -> httpx.Response:
            if "reasoning" in body:
                return httpx.Response(
                    400,
                    json={
                        "error": {
                            "message": "Reasoning is mandatory for this endpoint and cannot be disabled."
                        }
                    },
                )
            return _ok(body["model"])

        rec = Recorder(reply)
        settings = _settings(test_settings, llm_model_fast="z-ai/glm-5.3:free", llm_reasoning_fast=False)
        gw = LLMGateway(settings, transport=httpx.MockTransport(rec))
        assert (await gw.chat([{"role": "user", "content": "x"}], role="fast")).content == "ok"
        assert ["reasoning" in b for b in rec.bodies] == [True, False]
        assert all(s["cooling_down_s"] == 0 for s in gw.pool.stats())  # the 400 did not cool the key
        await gw.chat([{"role": "user", "content": "y"}], role="fast")
        assert "reasoning" not in rec.bodies[2]  # remembered: asked without it at once
        await gw.close()


class TestFreeOnly:
    def _free_only(self, test_settings: Settings, **kw: object) -> Settings:
        fields: dict[str, object] = {
            "llm_free_only": True,
            "llm_model_planner": PAID,
            "llm_model_fast": "openai/gpt-4.1-mini",
            "llm_fallback_models": ["anthropic/claude-sonnet-4.6", VL, LIGHT],
        }
        return _settings(test_settings, **{**fields, **kw})

    async def test_no_paid_model_is_ever_sent(self, test_settings: Settings) -> None:
        rec = Recorder()
        settings = self._free_only(test_settings, huggingface_api_keys=[SecretStr("hf_one")])
        gw = LLMGateway(settings, transport=httpx.MockTransport(rec))
        for role in ("planner", "fast", "vision", "voice"):
            await gw.chat([{"role": "user", "content": role}], role=role)  # type: ignore[arg-type]
        sent = [m for b in rec.bodies for m in [b["model"], *b.get("models", [])]]
        assert sent and all(is_free_model(m) for m in sent)
        assert rec.bodies[0]["models"] == [VL, LIGHT]  # the paid planner and fallback were left out
        assert all(is_free_model(m["model"]) for m in gw.available_models())  # the chat's picker too
        hf = next(p for p in gw.providers if p.name == "huggingface")
        assert all(not models for models in hf.models.values())  # Hugging Face models are not free
        await gw.close()

    async def test_a_remembered_paid_pick_is_ignored(self, test_settings: Settings) -> None:
        rec = Recorder()
        gw = LLMGateway(self._free_only(test_settings), transport=httpx.MockTransport(rec))
        token = PREFERRED_MODEL.set(f"openrouter::{PAID}")
        try:
            await gw.chat([{"role": "user", "content": "x"}])
        finally:
            PREFERRED_MODEL.reset(token)
        assert rec.bodies[0]["model"] == VL
        await gw.close()

    async def test_a_role_without_a_free_model_fails_clearly(self, test_settings: Settings) -> None:
        rec = Recorder()
        gw = LLMGateway(
            self._free_only(test_settings, llm_fallback_models=[]), transport=httpx.MockTransport(rec)
        )
        with pytest.raises(DependencyUnavailableError, match="GRIDWRIGHT_LLM_FREE_ONLY"):
            await gw.chat([{"role": "user", "content": "x"}], role="planner")
        assert rec.bodies == []  # refused before any request
        await gw.chat([{"role": "user", "content": "x"}], role="voice")  # the voice model is free
        assert [b["model"] for b in rec.bodies] == [OMNI]
        await gw.close()

    async def test_without_free_only_an_unconfigured_pick_is_ignored_too(
        self, test_settings: Settings
    ) -> None:
        rec = Recorder()
        gw = LLMGateway(_settings(test_settings), transport=httpx.MockTransport(rec))
        token = PREFERRED_MODEL.set("openrouter::vendor/not-configured")
        try:
            await gw.chat([{"role": "user", "content": "x"}])
        finally:
            PREFERRED_MODEL.reset(token)
        assert rec.bodies[0]["model"] == test_settings.llm_model_planner
        await gw.close()


class TestShaping:
    async def test_audio_goes_only_to_models_that_hear(self, test_settings: Settings) -> None:
        rec = Recorder()
        gw = LLMGateway(
            _settings(test_settings, llm_fallback_models=[LIGHT, VL]), transport=httpx.MockTransport(rec)
        )
        gw.capabilities.load(MODELS_API)
        await gw.chat([AUDIO_MESSAGE], role="voice")
        assert rec.bodies[0]["models"] == [OMNI]  # Lightning and Super VL cannot hear
        assert media_kinds(rec.bodies[0]["messages"]) == {"audio"}
        assert gw.accepts("voice", "audio") is True and gw.accepts("planner", "audio") is False
        await gw.close()

    async def test_audio_is_left_out_when_no_model_hears(self, test_settings: Settings) -> None:
        rec = Recorder()
        settings = _settings(test_settings, llm_model_voice=LIGHT, llm_fallback_models=[VL])
        gw = LLMGateway(settings, transport=httpx.MockTransport(rec))
        gw.capabilities.load(MODELS_API)
        await gw.chat([AUDIO_MESSAGE], role="voice")
        assert rec.bodies[0]["models"] == [LIGHT, VL]
        assert rec.bodies[0]["messages"][0]["content"] == [{"type": "text", "text": "Screen: {}"}]
        await gw.close()

    async def test_unknown_models_are_not_filtered_and_json_only_where_supported(
        self, test_settings: Settings
    ) -> None:
        rec = Recorder(lambda body: _ok(body["model"], '{"a": 1}'))
        gw = LLMGateway(_settings(test_settings, llm_model_fast=OMNI), transport=httpx.MockTransport(rec))
        await gw.chat([AUDIO_MESSAGE], role="fast", json_schema={"type": "object"})  # registry empty
        assert "response_format" in rec.bodies[0] and media_kinds(rec.bodies[0]["messages"]) == {"audio"}
        gw.capabilities.load(MODELS_API)
        await gw.chat([{"role": "user", "content": "x"}], role="fast", json_schema={"type": "object"})
        assert "response_format" not in rec.bodies[1]  # the omni model has no strict JSON mode
        await gw.close()


class TestAllowanceInTheGateway:
    async def test_requests_beyond_the_minute_fail_fast_without_a_call(self, test_settings: Settings) -> None:
        rec = Recorder()
        settings = _settings(test_settings, llm_free_rpm=1, llm_free_wait_seconds=0.0)
        gw = LLMGateway(settings, transport=httpx.MockTransport(rec))
        await gw.chat([{"role": "user", "content": "1"}], role="voice")
        with pytest.raises(FreeAllowanceError, match="requests a minute"):
            await gw.chat([{"role": "user", "content": "2"}], role="voice")
        assert len(rec.bodies) == 1
        stats = gw.key_stats()[0]
        assert stats["free_today"] == 1 and stats["free_last_minute"] == 1
        await gw.chat([{"role": "user", "content": "paid"}], role="planner")  # paid models are not counted
        assert len(rec.bodies) == 2
        await gw.close()

    async def test_openrouter_day_limit_stops_free_calls_until_midnight(
        self, test_settings: Settings
    ) -> None:
        def reply(body: dict[str, Any]) -> httpx.Response:
            return httpx.Response(
                429,
                json={
                    "error": {
                        "message": "Rate limit exceeded: free-models-per-day. Add 10 credits to unlock 1000"
                    }
                },
            )

        rec = Recorder(reply)
        gw = LLMGateway(_settings(test_settings), transport=httpx.MockTransport(rec))
        with pytest.raises(FreeAllowanceError, match="for today is used up"):
            await gw.chat([{"role": "user", "content": "1"}], role="voice")
        assert len(rec.bodies) == 1  # not retried: the day's limit is not a transient error
        with pytest.raises(FreeAllowanceError):
            await gw.chat([{"role": "user", "content": "2"}], role="voice")
        assert len(rec.bodies) == 1  # refused locally
        assert all(s["cooling_down_s"] == 0 for s in gw.pool.stats())  # paid models still go through the key
        await gw.close()

    async def test_upstream_rate_limit_does_not_cool_the_key(self, test_settings: Settings) -> None:
        busy = {
            "error": {
                "message": "Provider returned error",
                "metadata": {"raw": "temporarily rate-limited upstream"},
            }
        }
        rec = Recorder(
            lambda body: httpx.Response(429, json=busy) if body["model"] == VL else _ok(body["model"])
        )
        settings = _settings(test_settings, llm_model_vision=VL, llm_fallback_models=[])
        gw = LLMGateway(settings, transport=httpx.MockTransport(rec))
        with pytest.raises(DependencyUnavailableError, match="upstream") as raised:
            await gw.chat([{"role": "user", "content": "img"}], role="vision")
        assert not isinstance(raised.value, FreeAllowanceError)
        assert all(s["cooling_down_s"] == 0 for s in gw.pool.stats())
        assert (await gw.chat([{"role": "user", "content": "x"}], role="voice")).content == "ok"  # at once
        await gw.close()

    async def test_audio_refused_for_a_low_balance_does_not_cool_the_key(
        self, test_settings: Settings
    ) -> None:
        low = {
            "error": {"message": "This request requires at least $0.50 in balance for audio.", "code": 402}
        }
        rec = Recorder(lambda body: httpx.Response(402, json=low))
        gw = LLMGateway(_settings(test_settings), transport=httpx.MockTransport(rec))
        with pytest.raises(DependencyUnavailableError, match="audio input"):
            await gw.chat([AUDIO_MESSAGE], role="voice")
        assert len(rec.bodies) == 1 and all(s["cooling_down_s"] == 0 for s in gw.pool.stats())
        await gw.close()
