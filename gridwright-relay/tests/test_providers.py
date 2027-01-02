"""Provider request mapping and model discovery against mock transports."""

import asyncio
import json
from pathlib import Path
from unittest.mock import Mock

import httpx
import jsonschema
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from gridwright_relay.api import create_app
from gridwright_relay.config import PROVIDERS, Config, Route, load
from gridwright_relay.ledger import Ledger
from gridwright_relay.providers import TTL, metadata, retry_seconds
from gridwright_relay.router import Router

TOKEN = "example-token-for-testing-only"
AUTH = {"Authorization": "Bearer " + TOKEN}
URL = "/v1/chat/completions"
BODY = {"model": "chat", "messages": [{"role": "user", "content": "private question"}]}
PICTURE = {"type": "image_url", "image_url": {"url": "data:image/png;base64,YQ=="}}
OK = {"model": "served", "choices": [{"message": {"content": "answer"}}], "usage": {"total_tokens": 7}}


def listing(**record):
    return httpx.Response(200, json={"data": [{"id": "other"}, {"id": "vendor/model", **record}]})


@pytest.fixture
def make(monkeypatch):
    monkeypatch.setenv("RELAY_KEY_A", "first-secret")
    monkeypatch.setenv("RELAY_KEY_B", "second-secret")

    def build(provider="openrouter", **route):
        cloud = {
            "provider": provider,
            "model": "vendor/model",
            "pool": "one",
            "free": True,
            "keys": ["RELAY_KEY_A", "RELAY_KEY_B"],
        }
        return Config.model_validate(
            {
                "pools": {"one": {"rpm": 9, "rpd": 9}, "two": {"rpm": 9, "rpd": 9}},
                "routes": {
                    "cloud": cloud | route,
                    "local": {"url": "http://127.0.0.1:8080/v1", "model": "small", "pool": "two"},
                },
                "profiles": {"chat": {"routes": ["cloud", "local"], "local_only": False}},
            }
        )

    return build


def client(cfg, tmp_path, handler):
    return TestClient(create_app(cfg, TOKEN, tmp_path / "usage.db", httpx.MockTransport(handler)))


@pytest.mark.parametrize("provider", sorted(PROVIDERS))
def test_request_mapping(make, tmp_path, provider):
    handler = Mock(return_value=httpx.Response(200, json=OK))
    with client(make(provider), tmp_path, handler) as c:
        assert c.post(URL, json=BODY | {"max_tokens": 64}, headers=AUTH).is_success
    request = handler.call_args.args[0]
    sent = json.loads(request.content)
    assert str(request.url) == PROVIDERS[provider] + "/chat/completions"
    assert request.headers["authorization"] == "Bearer first-secret"
    limit, unused = ("max_completion_tokens", "max_tokens")
    if provider != "groq":
        limit, unused = unused, limit
    assert sent[limit] == 64
    assert unused not in sent
    assert sent.get("provider") == ({"require_parameters": True} if provider == "openrouter" else None)


def test_fallback_restores_the_standard_payload(make, tmp_path):
    handler = Mock(side_effect=[httpx.Response(503), httpx.Response(200, json=OK)])
    with client(make("groq"), tmp_path, handler) as c:
        assert c.post(URL, json=BODY, headers=AUTH).is_success
    sent = json.loads(handler.call_args.args[0].content)
    assert sent["model"] == "small" and sent["max_tokens"] == 512
    assert "max_completion_tokens" not in sent


def test_missing_model_moves_to_the_next_route(make, tmp_path):
    handler = Mock(side_effect=[httpx.Response(404, text="private"), httpx.Response(200, json=OK)])
    with client(make(), tmp_path, handler) as c:
        assert c.post(URL, json=BODY, headers=AUTH).is_success
    assert [call.args[0].url.host for call in handler.call_args_list] == ["openrouter.ai", "127.0.0.1"]


def test_named_provider_policy(make):
    for bad in (
        {"url": "https://elsewhere.invalid/v1"},
        {"remote": False},
        {"keys": []},
        {"free": False},
    ):
        with pytest.raises(ValidationError):
            make(**bad)
    with pytest.raises(ValidationError):
        make("unknown")


def test_example_configuration(monkeypatch):
    for name in ("OPENROUTER", "GEMINI", "GROQ", "NVIDIA"):
        monkeypatch.setenv("RELAY_KEY_" + name, "disposable")
    cfg = load(Path("examples/providers.toml"))
    assert {r.provider for r in cfg.routes.values()} == set(PROVIDERS)


@pytest.mark.parametrize(
    ("provider", "record", "expected"),
    [
        ("compatible", {}, {"listed": True}),
        ("nvidia", {"context_window": 0}, {"listed": True}),
        ("gemini", {"id": "models/vendor/model"}, {"listed": True}),
        (
            "groq",
            {"context_window": 8192, "max_completion_tokens": 1024},
            {"listed": True, "context": 8192, "max_output": 1024},
        ),
        (
            "openrouter",
            {
                "context_length": 4096,
                "architecture": {"input_modalities": ["text", "image", "hologram"]},
                "supported_parameters": ["tools"],
            },
            {"listed": True, "context": 4096, "inputs": ["image", "text"], "tools": True},
        ),
        ("openrouter", {"context_length": True, "architecture": {"input_modalities": [1]}}, {"listed": True}),
        ("openrouter", {"id": "someone-else"}, {"listed": False}),
    ],
)
def test_metadata(provider, record, expected):
    values = {"provider": provider, "model": "vendor/model", "pool": "one", "keys": ["RELAY_KEY_A"]}
    if provider == "compatible":
        values["url"] = "http://127.0.0.1:1/v1"
    route = Route.model_validate(values)
    found = metadata(route, {"data": [None, {"id": 5}, {"id": "vendor/model"} | record]})
    assert found.model_dump(exclude_none=True) == expected


def test_discovery_narrows_inputs_and_is_cached(make, tmp_path, monkeypatch):
    clock = Mock(return_value=1000.0)
    monkeypatch.setattr("gridwright_relay.providers.monotonic", clock)
    handler = Mock(return_value=listing(architecture={"input_modalities": ["text"]}))
    cfg = make(images=True)
    picture = BODY | {"messages": [{"role": "user", "content": [PICTURE]}]}
    with client(cfg, tmp_path, handler) as c:
        before = c.get("/v1/routes", headers=AUTH)
        handler.assert_not_called()
        assert before.json()["cloud"]["images"] and before.json()["cloud"]["discovered"] is None
        for _ in range(2):
            found = c.post("/v1/routes/cloud/refresh", headers=AUTH)
            assert found.is_success and not found.json()["images"]
        handler.assert_called_once()
        assert str(handler.call_args.args[0].url) == PROVIDERS["openrouter"] + "/models"
        contract = json.loads(Path("docs/contracts/routeinfo.json").read_text())
        for reply in (before.json()["cloud"], found.json()):
            jsonschema.validate(reply, contract)
        assert "secret" not in found.text and "RELAY_KEY" not in found.text
        # The configured flag said yes, the provider says the model cannot read pictures.
        assert c.post(URL, json=picture, headers=AUTH).status_code == 503
        handler.assert_called_once()
        # An old answer no longer overrules the operator, and the next refresh asks again.
        clock.return_value += TTL
        stale = c.get("/v1/routes", headers=AUTH).json()["cloud"]
        assert stale["stale"] and stale["images"]
        handler.return_value = listing(architecture={"input_modalities": ["text", "image"]})
        assert c.post("/v1/routes/cloud/refresh", headers=AUTH).json()["images"]
        assert handler.call_count == 2


def test_discovery_never_enables_an_input(make, tmp_path):
    handler = Mock(return_value=listing(architecture={"input_modalities": ["text", "image", "audio"]}))
    with client(make(), tmp_path, handler) as c:
        found = c.post("/v1/routes/cloud/refresh", headers=AUTH).json()
    assert not found["images"] and not found["audio"]


def test_refresh_restrictions(make, tmp_path):
    handler = Mock(return_value=listing())
    cfg = make()
    cfg.free_only = False
    cfg.routes["cloud"].free = False
    with client(cfg, tmp_path, handler) as c:
        assert c.get("/v1/routes").status_code == 401
        assert c.post("/v1/routes/cloud/refresh").status_code == 401
        assert c.post("/v1/routes/none/refresh", headers=AUTH).status_code == 404
        for header in ("X-Local-Only", "X-Free-Only"):
            assert c.post("/v1/routes/cloud/refresh", headers=AUTH | {header: "true"}).status_code == 403
        handler.assert_not_called()


def test_refresh_spends_shared_quota(make, tmp_path):
    cfg = make()
    cfg.pools["one"].rpd = 1
    handler = Mock(side_effect=[listing(), httpx.Response(200, json=OK)])
    with client(cfg, tmp_path, handler) as c:
        assert c.post("/v1/routes/cloud/refresh", headers=AUTH).is_success
        assert c.post(URL, json=BODY, headers=AUTH).is_success
        assert handler.call_args.args[0].url.host == "127.0.0.1"
        usage = c.get("/v1/usage", headers=AUTH).json()
        row = next(r for r in usage if r["profile"] == "@catalog")
        assert (row["route"], row["status"], row["attempts"], row["accounted_tokens"]) == (
            "cloud",
            "200",
            1,
            0,
        )


@pytest.mark.parametrize(
    ("answer", "code", "status"),
    [
        (httpx.Response(429, headers={"Retry-After": "90"}), 429, "429"),
        (httpx.Response(401, text="private"), 502, "401"),
        (httpx.Response(500, text="private"), 502, "500"),
        (httpx.Response(200, text="private"), 502, "upstream_error"),
        (httpx.Response(200, json={"data": "private"}), 502, "upstream_error"),
        (httpx.ConnectError("private"), 502, "upstream_error"),
    ],
)
def test_refresh_failures(make, tmp_path, answer, code, status):
    handler = Mock(side_effect=[answer, httpx.Response(200, json=OK)])
    with client(make(), tmp_path, handler) as c:
        failed = c.post("/v1/routes/cloud/refresh", headers=AUTH)
        assert failed.status_code == code
        assert "private" not in failed.text
        assert c.get("/v1/routes", headers=AUTH).json()["cloud"]["discovered"] is None
        assert c.get("/v1/usage", headers=AUTH).json()[0]["status"] == status
        assert c.get("/v1/queues", headers=AUTH).json()["one"]["running"] == 0
        # Chat learns from the failure: a cooling pool is skipped and a rejected key is not tried again.
        assert c.post(URL, json=BODY, headers=AUTH).is_success
        request = handler.call_args.args[0]
        assert request.url.host == ("127.0.0.1" if code == 429 else "openrouter.ai")
        if status == "401":
            assert request.headers["authorization"] == "Bearer second-secret"


def test_concurrent_and_canceled_refresh(make, tmp_path):
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def handler(request):
            calls.append(request)
            started.set()
            await release.wait()
            return listing()

        ledger = Ledger(tmp_path / "ledger.db")
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                router = Router(make(), ledger, http)
                first = asyncio.create_task(router.refresh("cloud", False, False))
                await asyncio.wait_for(started.wait(), 2)
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first
                assert ledger.active["one"] == router.schedulers["one"].running == 0
                assert ledger.usage()[0]["status"] == "interrupted"
                release.set()
                found = await asyncio.gather(*(router.refresh("cloud", False, False) for _ in range(3)))
                assert all(f.discovered and f.discovered.listed for f in found)
                assert len(calls) == 2
                router.cooldown["one"] = float("inf")
                router.catalog.entries.clear()
                with pytest.raises(HTTPException) as cooling:
                    await router.refresh("cloud", False, False)
                assert cooling.value.status_code == 429
                assert len(calls) == 2
        finally:
            ledger.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(("value", "seconds"), [("7", 7), ("0", 1), ("", 60), ("soon", 60), ("9" * 12, 60)])
def test_retry_seconds(value, seconds):
    assert retry_seconds(httpx.Response(429, headers={"Retry-After": value})) == seconds
