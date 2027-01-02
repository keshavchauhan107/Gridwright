import ast
import asyncio
import json
import sqlite3
from pathlib import Path
from unittest.mock import Mock

import httpx
import jsonschema
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from gridwright_relay.api import create_app
from gridwright_relay.config import Config, load
from gridwright_relay.ledger import Ledger
from gridwright_relay.providers import RouteInfo
from gridwright_relay.router import Chat, Chunk, Completion, Router

TOKEN = "example-token-for-testing-only"
AUTH = {"Authorization": "Bearer " + TOKEN}
BODY = {"model": "summary", "messages": [{"role": "user", "content": "private transcript"}]}
URL = "/v1/chat/completions"
OK = {"model": "served", "choices": [{"message": {"content": "answer"}}], "usage": {"total_tokens": 14}}


@pytest.fixture
def cfg(monkeypatch):
    monkeypatch.setenv("RELAY_KEY_A", "first")
    monkeypatch.setenv("RELAY_KEY_B", "second")
    return Config.model_validate(
        {
            "pools": {"one": {"rpm": 5, "rpd": 6}, "two": {"rpm": 5, "rpd": 10}},
            "routes": {
                "cloud": {
                    "url": "https://cloud.invalid/v1",
                    "model": "large",
                    "pool": "one",
                    "remote": True,
                    "free": True,
                    "keys": ["RELAY_KEY_A", "RELAY_KEY_B"],
                },
                "local": {"url": "http://127.0.0.1:8080/v1", "model": "small", "pool": "two"},
            },
            "profiles": {
                "summary": {"routes": ["cloud", "local"], "local_only": False},
                "chat": {"routes": ["local"]},
            },
        }
    )


def client(cfg, tmp_path, handler):
    return TestClient(create_app(cfg, TOKEN, tmp_path / "usage.db", httpx.MockTransport(handler)))


def test_contract_and_auth(cfg, tmp_path):
    handler = Mock(return_value=httpx.Response(200, json=OK))
    with client(cfg, tmp_path, handler) as c:
        assert c.get("/health").json() == {"status": "ok"}
        assert c.get("/v1/usage").status_code == 401
        assert c.get("/v1/queues").status_code == 401
        queues = c.get("/v1/queues", headers=AUTH).json()
        jsonschema.validate(queues, json.loads(Path("docs/contracts/queues.json").read_text()))
        assert queues["one"]["running"] == 0
        assert c.post(URL, json=BODY).status_code == 401
        for bad in ({"stream": "invalid"}, {"tools": []}, {"max_tokens": 513}, {"model": "not-defined"}):
            r = c.post(URL, json=BODY | bad, headers=AUTH)
            assert r.status_code in (404, 422)
            assert "private transcript" not in r.text
        handler.assert_not_called()
        r = c.post(URL, json=BODY, headers=AUTH)
        assert r.status_code == 200
        jsonschema.validate(r.json(), json.loads(Path("docs/contracts/completion.json").read_text()))
        usage = c.get("/v1/usage", headers=AUTH)
        jsonschema.validate(usage.json(), json.loads(Path("docs/contracts/usage.json").read_text()))
        assert usage.json()[0]["reported_tokens"] == 14
        assert "private transcript" not in usage.text
        assert "first" not in usage.text


def test_published_schemas():
    for model in (Chat, Completion, Chunk, RouteInfo):
        path = Path("docs/contracts") / f"{model.__name__.lower()}.json"
        assert json.loads(path.read_text()) == model.model_json_schema()


def test_single_owner(tmp_path):
    path = tmp_path / "ledger.db"
    first = Ledger(path)
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            Ledger(path)
    finally:
        first.db.close()


def test_attempt_cap_and_no_credential_leak(cfg, tmp_path):
    cfg.max_attempts = 1
    handler = Mock(return_value=httpx.Response(401, text="private"))
    with client(cfg, tmp_path, handler) as c:
        response = c.post(URL, json=BODY, headers=AUTH)
        assert response.status_code == 503
        assert "private" not in response.text
        handler.assert_called_once()


def test_rotation_and_restart(cfg, tmp_path):
    cfg.pools["one"].rpd = 2
    handler = Mock(return_value=httpx.Response(200, json=OK))
    with client(cfg, tmp_path, handler) as c:
        for _ in range(2):
            assert c.post(URL, json=BODY, headers=AUTH).is_success
    with client(cfg, tmp_path, handler) as c:
        assert c.post(URL, json=BODY, headers=AUTH).is_success
    requests = [call.args[0] for call in handler.call_args_list]
    assert [r.headers.get("authorization") for r in requests] == ["Bearer first", "Bearer second", None]
    assert [json.loads(r.content)["model"] for r in requests] == ["large", "large", "small"]


def test_budget_fallback_and_missing_totals(cfg, tmp_path):
    cfg.pools["one"].tpm = 5
    handler = Mock(
        return_value=httpx.Response(200, json=OK | {"usage": {"prompt_tokens": 6, "completion_tokens": 9}})
    )
    with client(cfg, tmp_path, handler) as c:
        assert c.post(URL, json=BODY, headers=AUTH).is_success
        assert handler.call_args.args[0].url.host == "127.0.0.1"
        cfg.pools["two"].tpd = 15
        assert c.post(URL, json=BODY, headers=AUTH).status_code == 429
        handler.assert_called_once()
        report = c.get("/v1/usage", headers=AUTH).json()
        assert len(report) == 1
        assert report[0]["reported_tokens"] == report[0]["accounted_tokens"] == 15


@pytest.mark.parametrize(
    ("code", "hosts"),
    [
        (429, ["cloud.invalid", "127.0.0.1", "127.0.0.1"]),
        (401, ["cloud.invalid"] * 3),
        (503, ["cloud.invalid", "127.0.0.1", "cloud.invalid"]),
    ],
)
def test_fallback(cfg, tmp_path, code, hosts):
    handler = Mock(
        side_effect=[
            httpx.Response(code, text="sensitive"),
            httpx.Response(200, json=OK),
            httpx.Response(200, json=OK),
        ]
    )
    with client(cfg, tmp_path, handler) as c:
        for _ in range(2):
            assert c.post(URL, json=BODY, headers=AUTH).is_success
    assert [call.args[0].url.host for call in handler.call_args_list] == hosts
    if code == 401:
        assert handler.call_args.args[0].headers["authorization"] == "Bearer second"


def test_restrictions(cfg, tmp_path):
    cfg.routes["cloud"].free = False
    cfg.free_only = False
    handler = Mock(return_value=httpx.Response(500, text="private"))
    with client(cfg, tmp_path, handler) as c:
        for header in ("X-Local-Only", "X-Free-Only"):
            r = c.post(URL, json=BODY, headers=AUTH | {header: "true"})
            assert r.status_code == 503
            assert "private" not in r.text
    assert all(call.args[0].url.host == "127.0.0.1" for call in handler.call_args_list)


def test_parallel_and_cancel(cfg, tmp_path):
    async def scenario():
        started = asyncio.Event()

        async def block(request):
            started.set()
            await asyncio.Event().wait()

        ledger = Ledger(tmp_path / "ledger.db")
        async with httpx.AsyncClient(transport=httpx.MockTransport(block)) as http:
            router = Router(cfg, ledger, http)
            chat = Chat.model_validate(BODY | {"model": "chat"})
            task = asyncio.create_task(router.complete(chat, True, True))
            await asyncio.wait_for(started.wait(), 2)
            with pytest.raises(HTTPException) as failed:
                await router.complete(chat, True, True)
            assert failed.value.status_code == 429
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert ledger.active["two"] == 0
            assert ledger.usage()[0]["status"] == "interrupted"
        ledger.close()

    asyncio.run(scenario())


def test_queue_rechecks_cooldown_before_spending_quota(cfg, tmp_path):
    cfg.pools["one"].max_pending = 1
    cfg.profiles["summary"].queue_wait_ms = 2000

    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        hosts = []

        async def handler(request):
            hosts.append(request.url.host)
            if request.url.host == "cloud.invalid":
                started.set()
                await release.wait()
                return httpx.Response(429, headers={"Retry-After": "60"})
            return httpx.Response(200, json=OK)

        ledger = Ledger(tmp_path / "ledger.db")
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                router = Router(cfg, ledger, http)
                chat = Chat.model_validate(BODY)
                first = asyncio.create_task(router.complete(chat, False, False))
                await asyncio.wait_for(started.wait(), 2)
                second = asyncio.create_task(router.complete(chat, False, False))
                await asyncio.sleep(0)
                assert router.schedulers["one"].snapshot()["waiting"]["interactive"] == 1
                assert len(await ledger.report()) == 1
                release.set()
                await asyncio.gather(first, second)
                assert hosts == ["cloud.invalid", "127.0.0.1", "127.0.0.1"]
                assert router.schedulers["one"].pending == 0
        finally:
            ledger.close()

    cfg.pools["two"].concurrency = 2
    asyncio.run(scenario())


def test_limits_roll_over(cfg, tmp_path, monkeypatch):
    clock = Mock(return_value=100000)
    monkeypatch.setattr("gridwright_relay.ledger.time", clock)
    cfg.pools["two"].rpm = 1
    cfg.pools["two"].rpd = 2
    with client(cfg, tmp_path, Mock(return_value=httpx.Response(200, json=OK))) as c:
        for seconds, code in [(0, 200), (5, 429), (60, 200), (120, 429), (86400, 200)]:
            clock.return_value = 100000 + seconds
            assert c.post(URL, json=BODY | {"model": "chat"}, headers=AUTH).status_code == code


def test_policy(cfg):
    assert load(Path("relay.toml")).profiles["summary"].local_only
    for field, value in [("pool", "bad"), ("free", False), ("remote", False)]:
        data = cfg.model_dump()
        data["routes"]["cloud"][field] = value
        with pytest.raises(ValidationError):
            Config.model_validate(data)


def test_independent():
    for path in Path("src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [n.name for n in node.names]
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            assert all(name.split(".")[0] != "gridwright" for name in names)


FIRST = b'data: {"model":"stub","choices":[{"delta":{"content":"first"}}]}\n\n'
END = b'data: {"model":"stub","choices":[],"usage":{"total_tokens":9}}\n\ndata: [DONE]\n\n'


def events(data):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=data)


def test_stream_retry_and_usage(cfg, tmp_path):
    for r in cfg.routes.values():
        r.streaming = True
    handler = Mock(side_effect=[events(b"data: invalid\n\n"), events(FIRST + END)])
    with client(cfg, tmp_path, handler) as c:
        response = c.post(
            URL, json=BODY | {"stream": True, "stream_options": {"include_usage": True}}, headers=AUTH
        )
        assert json.loads(handler.call_args.args[0].content)["stream_options"]["include_usage"]
        assert response.text.endswith("data: [DONE]\n\n")
        assert handler.call_count == 2
        usage = c.get("/v1/usage", headers=AUTH).json()
        assert any(row["reported_tokens"] == 9 for row in usage)


def test_never_replay_partial(cfg, tmp_path):
    for r in cfg.routes.values():
        r.streaming = True
    handler = Mock(return_value=events(FIRST + b"data: private error\n\n"))
    with client(cfg, tmp_path, handler) as c:
        response = c.post(URL, json=BODY | {"stream": True}, headers=AUTH)
        assert "first" in response.text and "interrupted" in response.text
        assert "private" not in response.text and "[DONE]" not in response.text
        handler.assert_called_once()


@pytest.mark.parametrize(
    ("feature", "part"),
    [
        ("images", {"type": "image_url", "image_url": {"url": "data:image/png;base64,YQ=="}}),
        ("audio", {"type": "input_audio", "input_audio": {"format": "wav", "data": "YQ=="}}),
    ],
)
def test_capability_gating(cfg, tmp_path, feature, part):
    body = {"model": "summary", "stream": True, "messages": [{"role": "user", "content": [part]}]}
    handler = Mock(return_value=events(FIRST + END))
    with client(cfg, tmp_path, handler) as c:
        assert c.post(URL, json=body, headers=AUTH).status_code == 503
        cfg.routes["local"].streaming = True
        cfg.routes["cloud"].streaming = True
        setattr(cfg.routes["cloud"], feature, True)
        assert c.post(URL, json=body, headers=AUTH | {"X-Local-Only": "true"}).status_code == 503
        handler.assert_not_called()
        assert c.post(URL, json=body, headers=AUTH).is_success
        sent = json.loads(handler.call_args.args[0].content)
        assert sent["stream"] and sent["messages"] == body["messages"]
