from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.geo.gazetteer import make_gazetteer
from gridwright.geo.osm import GeoService
from gridwright.llm.gateway import (
    KeyPool,
    LLMGateway,
    OpenRouterClient,
    ScriptedLLM,
    parse_arguments,
    tool_call,
)
from gridwright.services.container import Services


def _settings(test_settings: Settings, **kw: object) -> Settings:
    return test_settings.model_copy(
        update={
            "openrouter_api_keys": [SecretStr("key-aaaa"), SecretStr("key-bbbb")],
            "llm_max_retries": 3,
            # These tests exercise hand-over from local/Gemini to OpenRouter, so they put OpenRouter after them;
            # the default order (OpenRouter first) has its own test.
            "llm_provider_order": ["local", "gemini", "openrouter", "huggingface"],
            # The 402 tests below cover paid-only keys; the free-model fallback has its own test.
            "llm_free_models": [],
            "llm_free_models_vision": [],
            **kw,
        }
    )


class TestGateway:
    def test_parse_arguments(self) -> None:
        assert parse_arguments('{"a": 1}') == {"a": 1}
        assert parse_arguments('```json\n{"a": 2}\n```') == {"a": 2}
        assert parse_arguments('noise {"a": 3} trailing') == {"a": 3}
        assert parse_arguments("") == {}
        assert "_raw" in parse_arguments("{broken")

    def test_key_pool_rotation_and_cooldown(self) -> None:
        pool = KeyPool(["k1", "k2"], cooldown_s=60)
        first = pool.acquire()
        assert first is not None
        pool.penalise(first)
        second = pool.acquire()
        assert second is not None and second.key != first.key
        pool.penalise(second)
        assert pool.acquire() is None
        assert pool.soonest_available_in() > 0
        assert pool.stats()[0]["key"].startswith("...")
        with pytest.raises(DependencyUnavailableError):
            KeyPool([])

    async def test_rate_limited_key_falls_over_to_next(self, test_settings: Settings) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            key = request.headers["Authorization"].split()[-1]
            seen.append(key)
            body = json.loads(request.content)
            assert body["models"][0] == test_settings.llm_model_planner
            if key == "key-aaaa":
                return httpx.Response(429, headers={"Retry-After": "30"}, json={"error": "rate limited"})
            return httpx.Response(
                200,
                json={
                    "model": "x/y",
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "c1",
                                        "type": "function",
                                        "function": {
                                            "name": "validate_feeder",
                                            "arguments": '{"feeder": "F1"}',
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                },
            )

        client = OpenRouterClient(_settings(test_settings), transport=httpx.MockTransport(handler))
        response = await client.chat([{"role": "user", "content": "hi"}], tools=[{"type": "function"}])
        assert seen == ["key-aaaa", "key-bbbb"]
        assert response.tool_calls[0].name == "validate_feeder"
        assert response.tool_calls[0].arguments == {"feeder": "F1"}
        assert response.as_message()["tool_calls"][0]["function"]["name"] == "validate_feeder"
        stats = {s["key"]: s for s in client.pool.stats()}
        assert stats["...bbbb"]["requests"] == 1 and stats["...aaaa"]["cooling_down_s"] > 0
        await client.close()

    async def test_all_keys_failing(self, test_settings: Settings) -> None:
        client = OpenRouterClient(
            _settings(test_settings),
            transport=httpx.MockTransport(lambda r: httpx.Response(402, json={"error": "no credit"})),
        )
        with pytest.raises(DependencyUnavailableError, match="All OpenRouter keys failed"):
            await client.chat([{"role": "user", "content": "hi"}])
        await client.close()

    async def test_low_credit_lowers_max_tokens(self, test_settings: Settings) -> None:
        calls = []
        budget = {"key-aaaa": 3964, "key-bbbb": 2616}

        def handler(request: httpx.Request) -> httpx.Response:
            key = request.headers["Authorization"].removeprefix("Bearer ")
            cap = json.loads(request.content)["max_tokens"]
            calls.append((key, cap))
            if cap > budget[key]:
                return httpx.Response(
                    402,
                    json={
                        "error": {
                            "message": f"You requested up to {cap} tokens, but can only afford {budget[key]}."
                        }
                    },
                )
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        client = OpenRouterClient(_settings(test_settings), transport=httpx.MockTransport(handler))
        response = await client.chat([{"role": "user", "content": "hi"}])
        assert response.content == "ok"
        # the lowered cap is retried on the same key and does not use up an attempt
        assert calls == [("key-aaaa", 4096), ("key-aaaa", 3900)]
        await client.close()

    async def test_out_of_credit_switches_to_free_models_on_the_same_key(
        self, test_settings: Settings
    ) -> None:
        calls: list[tuple[str, str, list[str] | None]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            key = request.headers["Authorization"].removeprefix("Bearer ")
            body = json.loads(request.content)
            calls.append((key, body["model"], body.get("models")))
            if not body["model"].endswith(":free"):
                return httpx.Response(
                    402,
                    json={"error": {"message": "You requested up to 4096 tokens, but can only afford 2112."}},
                )
            return httpx.Response(
                200, json={"model": body["model"], "choices": [{"message": {"content": "free"}}]}
            )

        settings = _settings(
            test_settings,
            huggingface_api_keys=[SecretStr("hf_one")],  # a fallback exists, yet the free model answers first
            llm_free_models=["vendor/a:free", "vendor/b:free"],
            llm_free_models_vision=["vendor/v:free"],
        )
        client = LLMGateway(settings, transport=httpx.MockTransport(handler))
        response = await client.chat([{"role": "user", "content": "hi"}])
        assert response.content == "free" and response.provider == "openrouter"
        assert calls[1] == ("key-aaaa", "vendor/a:free", ["vendor/a:free", "vendor/b:free"])
        assert len(calls) == 2  # one 402, then the same key with the free models
        assert all(s["cooling_down_s"] == 0 for s in client.pool.stats())  # the 402 did not cool the key
        assert (
            await client.chat([{"role": "user", "content": "img"}], role="vision")
        ).model == "vendor/v:free"
        assert "openrouter::vendor/a:free" in {m["id"] for m in client.available_models()}  # pickable
        await client.close()

    async def test_out_of_credit_reports_the_402(self, test_settings: Settings) -> None:
        client = OpenRouterClient(
            _settings(test_settings),
            transport=httpx.MockTransport(
                lambda r: httpx.Response(402, json={"error": {"message": "but can only afford 200."}})
            ),
        )
        with pytest.raises(DependencyUnavailableError, match=r"HTTP 402.*afford 200"):
            await client.chat([{"role": "user", "content": "hi"}])
        await client.close()

    async def test_bad_request_is_not_retried(self, test_settings: Settings) -> None:
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(1)
            return httpx.Response(400, json={"error": "bad"})

        client = OpenRouterClient(_settings(test_settings), transport=httpx.MockTransport(handler))
        with pytest.raises(DependencyUnavailableError, match="rejected"):
            await client.chat([{"role": "user", "content": "hi"}])
        assert len(calls) == 1
        await client.close()

    async def test_huggingface_takes_over_when_openrouter_fails(self, test_settings: Settings) -> None:
        calls: list[tuple[str, str, dict[str, object]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            key = request.headers["Authorization"].removeprefix("Bearer ")
            body = json.loads(request.content)
            calls.append((request.url.host, key, body))
            if request.url.host == "openrouter.ai":
                return httpx.Response(401, json={"error": "invalid key"})
            return httpx.Response(
                200, json={"model": body["model"], "choices": [{"message": {"content": "hf"}}]}
            )

        settings = _settings(test_settings, huggingface_api_keys=[SecretStr("hf_one"), SecretStr("hf_two")])
        client = LLMGateway(settings, transport=httpx.MockTransport(handler))
        response = await client.chat([{"role": "user", "content": "hi"}], role="vision")
        assert response.content == "hf" and response.provider == "huggingface"
        assert [c[0] for c in calls] == ["openrouter.ai"] * 2 + [
            "router.huggingface.co"
        ]  # each key once, no waiting
        hf_body = calls[-1][2]
        assert hf_body["model"] == settings.huggingface_model_vision and "models" not in hf_body
        assert calls[-1][1].startswith("hf_")
        assert {s["provider"] for s in client.key_stats()} == {"openrouter", "huggingface"}
        await client.close()

    async def test_low_credit_goes_to_huggingface_instead_of_a_short_reply(
        self, test_settings: Settings
    ) -> None:
        caps: list[tuple[str, int]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            cap = json.loads(request.content)["max_tokens"]
            caps.append((request.url.host, cap))
            if request.url.host == "openrouter.ai":
                return httpx.Response(402, json={"error": {"message": "but can only afford 1500."}})
            return httpx.Response(200, json={"choices": [{"message": {"content": "full"}}]})

        client = LLMGateway(
            _settings(test_settings, huggingface_api_keys=[SecretStr("hf_one")]),
            transport=httpx.MockTransport(handler),
        )
        assert (await client.chat([{"role": "user", "content": "hi"}])).content == "full"
        assert ("router.huggingface.co", 4096) in caps and all(cap == 4096 for _, cap in caps)
        await client.close()

    async def test_low_credit_takes_the_short_reply_when_huggingface_fails_too(
        self, test_settings: Settings
    ) -> None:
        caps: list[tuple[str, str, int]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            key = request.headers["Authorization"].removeprefix("Bearer ")
            cap = json.loads(request.content)["max_tokens"]
            caps.append((request.url.host, key, cap))
            if request.url.host != "openrouter.ai":
                return httpx.Response(402, json={"error": "You have no remaining credits."})
            if cap > 1500:
                return httpx.Response(402, json={"error": {"message": "but can only afford 1500."}})
            return httpx.Response(200, json={"choices": [{"message": {"content": "short"}}]})

        client = LLMGateway(
            _settings(test_settings, huggingface_api_keys=[SecretStr("hf_one")]),
            transport=httpx.MockTransport(handler),
        )
        response = await client.chat([{"role": "user", "content": "hi"}])
        assert response.content == "short" and response.provider == "openrouter"
        assert caps[-1] == ("openrouter.ai", "key-aaaa", 1436)  # the key that offered, despite its cooldown
        assert any(host == "router.huggingface.co" for host, _, _ in caps)
        await client.close()

    async def test_a_refused_huggingface_model_falls_to_the_next(self, test_settings: Settings) -> None:
        models: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            models.append(body["model"])
            if body["model"] == "org/first":
                return httpx.Response(400, json={"error": "model not supported by any provider"})
            assert body.get("stream_options") == {"include_usage": True}
            chunk = {
                "model": body["model"],
                "choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}],
            }
            return httpx.Response(200, text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")

        settings = test_settings.model_copy(
            update={
                "huggingface_api_keys": [SecretStr("hf_one")],  # Hugging Face alone, no OpenRouter keys
                "huggingface_model_planner": "org/first",
                "huggingface_fallback_models": ["org/second"],
            }
        )
        client = LLMGateway(settings, transport=httpx.MockTransport(handler))
        texts: list[str] = []

        async def on_text(text: str) -> None:
            texts.append(text)

        response = await client.chat([{"role": "user", "content": "hi"}], on_text=on_text)
        assert models == ["org/first", "org/second"]
        assert response.content == "ok" and response.model == "org/second" and texts[-1] == "ok"
        await client.close()

    async def test_all_providers_failing_names_both(self, test_settings: Settings) -> None:
        client = LLMGateway(
            _settings(test_settings, huggingface_api_keys=[SecretStr("hf_one")]),
            transport=httpx.MockTransport(lambda r: httpx.Response(402, json={"error": "no credit"})),
        )
        with pytest.raises(
            DependencyUnavailableError, match=r"openrouter: .*huggingface: All Hugging Face keys"
        ):
            await client.chat([{"role": "user", "content": "hi"}])
        await client.close()

    async def test_local_server_first_and_skipped_for_vision(self, test_settings: Settings) -> None:
        calls: list[tuple[str, str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            calls.append((request.url.host, request.url.path, body["model"]))
            return httpx.Response(200, json={"choices": [{"message": {"content": request.url.host}}]})

        settings = _settings(
            test_settings, local_llm_base_url="http://10.0.0.5:8080/v1/", local_llm_model="m"
        )
        assert settings.llm_providers == ["local", "openrouter"]
        client = LLMGateway(settings, transport=httpx.MockTransport(handler))
        response = await client.chat([{"role": "user", "content": "hi"}], role="fast")
        assert response.provider == "local" and calls == [("10.0.0.5", "/v1/chat/completions", "m")]
        # A text-only local model: vision goes straight to OpenRouter.
        assert (
            await client.chat([{"role": "user", "content": "img"}], role="vision")
        ).provider == "openrouter"
        await client.close()

    async def test_openrouter_is_tried_first_by_default(
        self, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hosts: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            hosts.append(request.url.host)
            return httpx.Response(200, json={"choices": [{"message": {"content": request.url.host}}]})

        settings = _settings(
            test_settings,
            local_llm_base_url="http://10.0.0.5:8080/v1",
            gemini_api_keys=[SecretStr("AIza-gem1")],
            llm_provider_order=Settings.model_fields["llm_provider_order"].get_default(
                call_default_factory=True
            ),
        )
        assert settings.llm_providers == ["openrouter", "local", "gemini"]
        client = LLMGateway(settings, transport=httpx.MockTransport(handler))
        assert (await client.chat([{"role": "user", "content": "hi"}])).provider == "openrouter"
        assert hosts == ["openrouter.ai"]  # Gemini and the local server are never asked
        await client.close()
        # The order is configurable from the environment (comma-separated, unlisted providers go last).
        monkeypatch.setenv("GRIDWRIGHT_LLM_PROVIDER_ORDER", "gemini, openrouter")
        assert Settings(_env_file=None).llm_provider_order == ["gemini", "openrouter"]  # type: ignore[call-arg]
        assert settings.model_copy(update={"llm_provider_order": ["gemini", "openrouter"]}).llm_providers == [
            "gemini",
            "openrouter",
            "local",
        ]

    async def test_unreachable_local_server_falls_back(self, test_settings: Settings) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "10.0.0.5":
                raise httpx.ConnectError("refused")
            return httpx.Response(200, json={"choices": [{"message": {"content": "remote"}}]})

        settings = _settings(test_settings, local_llm_base_url="http://10.0.0.5:8080/v1", llm_max_retries=1)
        client = LLMGateway(settings, transport=httpx.MockTransport(handler))
        assert (await client.chat([{"role": "user", "content": "hi"}])).content == "remote"
        await client.close()

    async def test_local_server_error_is_not_retried(self, test_settings: Settings) -> None:
        hosts: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            hosts.append(request.url.host)
            if request.url.host == "10.0.0.5":
                return httpx.Response(500, json={"error": {"message": "does not match the expected format"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": "remote"}}]})

        settings = _settings(test_settings, local_llm_base_url="http://10.0.0.5:8080/v1")
        client = LLMGateway(settings, transport=httpx.MockTransport(handler))
        assert (await client.chat([{"role": "user", "content": "hi"}])).content == "remote"
        assert hosts == ["10.0.0.5", "openrouter.ai"]
        await client.close()

    async def test_gemini_models_per_role_before_openrouter(self, test_settings: Settings) -> None:
        bodies: list[tuple[str, dict]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            bodies.append((request.url.host, body))
            return httpx.Response(200, json={"choices": [{"message": {"content": body["model"]}}]})

        settings = _settings(test_settings, gemini_api_keys=[SecretStr("AIza-gem1")])
        assert settings.llm_providers == ["gemini", "openrouter"]
        client = LLMGateway(settings, transport=httpx.MockTransport(handler))
        for role in ("planner", "fast", "vision"):
            response = await client.chat([{"role": "user", "content": "hi"}], role=role)
            assert response.provider == "gemini"
            assert response.content == getattr(settings, f"gemini_models_{role}")[0]
        host, body = bodies[0]
        assert host == "generativelanguage.googleapis.com" and "models" not in body
        assert body["reasoning_effort"] == "low" and body["max_tokens"] == settings.gemini_min_max_tokens
        await client.close()

    async def test_rate_limited_gemini_model_hands_over_to_the_next(self, test_settings: Settings) -> None:
        models: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            models.append(body["model"])
            if body["model"] == "g-a":
                details = [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "40s"}]
                return httpx.Response(429, json=[{"error": {"code": 429, "details": details}}])
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        settings = test_settings.model_copy(
            update={"gemini_api_keys": [SecretStr("AIza-gem1")], "gemini_models_planner": ["g-a", "g-b"]}
        )
        client = LLMGateway(settings, transport=httpx.MockTransport(handler))
        assert (await client.chat([{"role": "user", "content": "hi"}])).content == "ok"
        assert models == ["g-a", "g-b"]
        # The key itself is fine (other models still answer); only g-a waits out its limit.
        assert client.key_stats()[0]["cooling_down_s"] == 0
        assert (await client.chat([{"role": "user", "content": "again"}])).content == "ok"
        assert models == ["g-a", "g-b", "g-b"]
        await client.close()

    async def test_busy_gemini_model_hands_over_and_key_errors_are_not_model_limits(
        self, test_settings: Settings
    ) -> None:
        models: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            models.append(body["model"])
            if body["model"] == "g-busy":
                return httpx.Response(503, json=[{"error": {"code": 503, "message": "high demand"}}])
            if len(models) == 2:  # a timeout on the next model: a key-wide failure, not a model limit
                raise httpx.ReadTimeout("slow")
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        settings = test_settings.model_copy(
            update={
                "gemini_api_keys": [SecretStr("AIza-gem1"), SecretStr("AIza-gem2")],
                "gemini_models_planner": ["g-busy", "g-ok"],
            }
        )
        client = LLMGateway(settings, transport=httpx.MockTransport(handler))
        assert (await client.chat([{"role": "user", "content": "hi"}])).content == "ok"
        assert models == ["g-busy", "g-ok", "g-ok"]  # busy model not retried; the timeout retries on key 2
        await client.close()

    async def test_hung_gemini_model_hands_over_to_the_next(self, test_settings: Settings) -> None:
        models: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            models.append(json.loads(request.content)["model"])
            if models[-1] == "g-hung":  # overloaded models can time out instead of answering 503
                raise httpx.ReadTimeout("")
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        settings = test_settings.model_copy(
            update={"gemini_api_keys": [SecretStr("AIza-gem1")], "gemini_models_planner": ["g-hung", "g-ok"]}
        )
        client = LLMGateway(settings, transport=httpx.MockTransport(handler))
        assert (await client.chat([{"role": "user", "content": "hi"}])).content == "ok"
        assert models == ["g-hung", "g-ok"]
        assert (await client.chat([{"role": "user", "content": "hi"}])).content == "ok"
        assert models[-1] == "g-ok"  # the hung model rests for a while
        await client.close()

    async def test_gemini_thought_signature_is_sent_back(self, test_settings: Settings) -> None:
        call = {
            "id": "c1",
            "type": "function",
            "function": {"name": "list_feeders", "arguments": "{}"},
            "extra_content": {"google": {"thought_signature": "sig=="}},
        }
        response = LLMGateway._parse({"choices": [{"message": {"content": None, "tool_calls": [call]}}]})
        assert response.as_message()["tool_calls"] == [call]

    def test_gemini_keys_from_file(self, tmp_path) -> None:  # type: ignore[no-untyped-def]
        keys = tmp_path / "gemini_keys.txt"
        keys.write_text("# AI Studio\nAIza-one\n", encoding="utf-8")
        settings = Settings(
            _env_file=None,
            gemini_api_keys_file=keys,
            gemini_models_fast="a, b",
        )
        assert [k.get_secret_value() for k in settings.gemini_api_keys] == ["AIza-one"]
        assert settings.gemini_models_fast == ["a", "b"] and settings.llm_providers == ["gemini"]

    def test_no_keys_at_all(self, test_settings: Settings) -> None:
        with pytest.raises(DependencyUnavailableError, match="GRIDWRIGHT_HUGGINGFACE_API_KEYS"):
            LLMGateway(test_settings)

    async def test_scripted(self) -> None:
        llm = ScriptedLLM([tool_call("x", a=1)])
        first = await llm.chat([{"role": "user", "content": "q"}])
        assert first.tool_calls[0].arguments == {"a": 1}
        assert (await llm.chat([])).content == "(script finished)"


class TestGeo:
    async def test_geocode_route_roads(self, test_settings: Settings) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if "/search" in request.url.path:
                assert request.headers["User-Agent"].startswith("Gridwright")
                return httpx.Response(
                    200,
                    json=[
                        {
                            "display_name": "Elm Grove, Metro City",
                            "lon": "77.25",
                            "lat": "28.72",
                            "type": "suburb",
                            "boundingbox": ["28.71", "28.73", "77.24", "77.26"],
                        }
                    ],
                )
            if "/route/v1/" in request.url.path:
                return httpx.Response(
                    200,
                    json={
                        "routes": [
                            {
                                "distance": 1234.5,
                                "duration": 99,
                                "geometry": {"coordinates": [[77.2551, 28.7120], [77.2560, 28.7200]]},
                            }
                        ]
                    },
                )
            if "interpreter" in str(request.url):
                return httpx.Response(
                    200,
                    json={
                        "elements": [
                            {
                                "type": "way",
                                "id": 1,
                                "tags": {"highway": "primary"},
                                "geometry": [{"lon": 77.1, "lat": 28.1}, {"lon": 77.2, "lat": 28.2}],
                            }
                        ]
                    },
                )
            return httpx.Response(404)

        geo = GeoService(
            test_settings.model_copy(update={"geo_offline": False}), transport=httpx.MockTransport(handler)
        )
        places = await geo.geocode("Elm Grove", near=(77.25, 28.71))
        assert places[0].lonlat == (77.25, 28.72) and places[0].bbox is not None
        assert await geo.geocode("Elm Grove") == places  # cached
        route = await geo.route([(77.255, 28.712), (77.256, 28.721)])
        assert route.source == "osrm" and route.distance_m == 1234.5
        assert route.coordinates[0] == (77.255, 28.712) and route.coordinates[-1] == (77.256, 28.721)
        roads = await geo.roads((77.0, 28.0, 77.3, 28.3))
        assert roads["features"][0]["properties"]["highway"] == "primary"
        await geo.close()

    async def test_offline_and_failures(self, test_settings: Settings) -> None:
        offline = GeoService(test_settings)
        assert (await offline.route([(77.0, 28.0), (77.01, 28.0)])).source == "straight"
        assert await offline.geocode("anything") == []
        assert (await offline.roads((0, 0, 1, 1)))["features"] == []
        failing = GeoService(
            test_settings.model_copy(update={"geo_offline": False}),
            transport=httpx.MockTransport(lambda r: httpx.Response(503)),
        )
        route = await failing.route([(77.0, 28.0), (77.01, 28.0)])
        assert route.source == "straight" and route.warning
        assert await failing.geocode("x y") == []
        with pytest.raises(ValueError, match="two points"):
            await failing.route([(77.0, 28.0)])

    async def test_gazetteer_prefers_known_substations(
        self, services: Services, test_settings: Settings
    ) -> None:
        geo = GeoService(test_settings, gazetteer=make_gazetteer(services))
        places = await geo.geocode("RIVERSIDE GRID")
        assert places[0].source == "gridplan" and places[0].ref == "RVSD"
        area = await geo.geocode("FEEDER ONE")
        assert area and area[0].kind == "feeder_area"


async def test_photon_fallback_when_nominatim_refuses(test_settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "nominatim" in str(request.url):
            return httpx.Response(403, text="Access denied")
        if "photon" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "properties": {"name": "Linden", "city": "Fairview", "osm_value": "suburb"},
                            "geometry": {"coordinates": [77.3755, 28.6036]},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    geo = GeoService(
        test_settings.model_copy(update={"geo_offline": False}), transport=httpx.MockTransport(handler)
    )
    places = await geo.geocode("linden fairview")
    assert places[0].source == "photon" and places[0].lonlat == (77.3755, 28.6036)
    assert places[0].name == "Linden, Fairview"
    await geo.close()


def test_keys_file_is_merged_with_env_keys(tmp_path) -> None:  # type: ignore[no-untyped-def]
    keys = tmp_path / "keys.txt"
    keys.write_text(
        "# header\nkey-file-1   # account a\n\n# key-disabled\nkey-env-1\nkey-file-2\n", encoding="utf-8"
    )
    settings = Settings(_env_file=None, openrouter_api_keys="key-env-1", openrouter_api_keys_file=keys)  # type: ignore[call-arg]
    assert [k.get_secret_value() for k in settings.openrouter_api_keys] == [
        "key-env-1",
        "key-file-1",
        "key-file-2",
    ]


def test_huggingface_keys_from_env_and_file(tmp_path) -> None:  # type: ignore[no-untyped-def]
    keys = tmp_path / "hf.txt"
    keys.write_text("hf_file_1  # account a\nhf_env_1\n", encoding="utf-8")
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        openrouter_api_keys="",
        huggingface_api_keys="hf_env_1, hf_env_2",
        huggingface_api_keys_file=keys,
    )
    assert [k.get_secret_value() for k in settings.huggingface_api_keys] == [
        "hf_env_1",
        "hf_env_2",
        "hf_file_1",
    ]
    assert settings.llm_enabled and settings.llm_providers == ["huggingface"]


def test_missing_keys_file_is_an_error(tmp_path) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValueError, match="not found"):
        Settings(_env_file=None, openrouter_api_keys_file=tmp_path / "nope.txt")  # type: ignore[call-arg]
