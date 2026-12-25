from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from gridwright.agents.genui import UiBuilder
from gridwright.agents.prompts import SPECIALISTS, SUPERVISOR_TOOLS
from gridwright.agents.tools import TOOLS
from gridwright.config import Settings
from gridwright.services.web_search import WebSearch, WebSearchError, parse_duckduckgo

DDG_PAGE = """
<div class="result results_links results_links_deep web-result ">
 <div class="links_main links_deep result__body">
  <h2 class="result__title"><a rel="nofollow" class="result__a"
   href="https://duckduckgo.com/y.js?ad_domain=ads.example&amp;u3=x">Sponsored thing</a></h2>
  <a class="result__snippet" href="#">Buy now</a>
 </div>
</div>
<div class="result results_links results_links_deep web-result ">
 <div class="links_main links_deep result__body">
  <h2 class="result__title"><a rel="nofollow" class="result__a"
   href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fcea.nic.in%2Fregulations%2F&amp;rut=abc">CEA <b>Regulations</b></a></h2>
  <a class="result__snippet" href="#">Central Electricity Authority (Measures relating to Safety and
   Electric Supply) Regulations, 2023 &amp; amendments.</a>
 </div>
</div>
<div class="result results_links results_links_deep web-result ">
 <div class="links_main links_deep result__body">
  <h2 class="result__title"><a rel="nofollow" class="result__a" href="https://example.org/xlpe">XLPE cable datasheet</a></h2>
  <a class="result__snippet" href="#">300 sq.mm 11 kV XLPE: current rating 405 A in ground.</a>
 </div>
</div>
"""


def _settings(test_settings: Settings, **kw: Any) -> Settings:
    return test_settings.model_copy(update={"geo_offline": False, **kw})


def _tavily_ok(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    return httpx.Response(
        200,
        json={
            "query": body["query"],
            "answer": "The CEA safety regulations were notified in 2023.",
            "results": [
                {
                    "title": "CEA Safety Regulations 2023",
                    "url": "https://cea.nic.in/regulations/",
                    "content": "Measures relating to   safety\n and electric supply.",
                    "score": 0.9,
                },
                {"title": "No URL", "content": "dropped"},
            ],
        },
    )


class TestDuckDuckGoParser:
    def test_unwraps_redirects_and_skips_ads(self) -> None:
        results = parse_duckduckgo(DDG_PAGE)
        assert [r.url for r in results] == ["https://cea.nic.in/regulations/", "https://example.org/xlpe"]
        assert results[0].title == "CEA Regulations"
        assert "Regulations, 2023 & amendments." in results[0].excerpt

    def test_empty_page(self) -> None:
        assert parse_duckduckgo("<html></html>") == []


class TestWebSearch:
    async def test_tavily_request_and_digest(self, test_settings: Settings) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return _tavily_ok(request)

        web = WebSearch(
            _settings(test_settings, tavily_api_keys=[SecretStr("tvly-1")]),
            transport=httpx.MockTransport(handler),
        )
        out = await web.search("CEA safety regulations", include_domains=["https://www.cea.nic.in/x"])
        body = json.loads(seen[0].content)
        assert seen[0].headers["Authorization"] == "Bearer tvly-1"
        assert body["include_domains"] == ["cea.nic.in"] and body["max_results"] == 5
        assert out.provider == "tavily" and out.answer
        assert [r.url for r in out.results] == ["https://cea.nic.in/regulations/"]
        assert out.results[0].excerpt == "Measures relating to safety and electric supply."
        # cached: a repeated query is not sent again
        await web.search("cea safety regulations ", include_domains=["cea.nic.in"])
        assert len(seen) == 1

    async def test_rate_limited_key_cools_down_and_next_key_answers(self, test_settings: Settings) -> None:
        keys: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            keys.append(request.headers["Authorization"])
            if request.headers["Authorization"] == "Bearer tvly-1":
                return httpx.Response(429, json={"detail": "rate limit"})
            return _tavily_ok(request)

        settings = _settings(
            test_settings,
            tavily_api_keys=[SecretStr("tvly-1"), SecretStr("tvly-2")],
            web_search_duckduckgo_fallback=False,
        )
        web = WebSearch(settings, transport=httpx.MockTransport(handler))
        assert (
            await web.search("q1")
        ).provider == "tavily"  # tvly-1 refused, tvly-2 answers in the same search
        assert keys == ["Bearer tvly-1", "Bearer tvly-2"]
        await web.search("q2")
        await web.search("q3")
        assert keys.count("Bearer tvly-1") == 1  # cooled down after its 429, not asked again

    async def test_every_key_refused_without_fallback(self, test_settings: Settings) -> None:
        settings = _settings(
            test_settings, tavily_api_keys=[SecretStr("tvly-1")], web_search_duckduckgo_fallback=False
        )
        web = WebSearch(settings, transport=httpx.MockTransport(lambda r: httpx.Response(432)))
        with pytest.raises(WebSearchError, match="432"):
            await web.search("q")
        with pytest.raises(WebSearchError, match="cooling down"):
            await web.search("another")

    async def test_falls_back_to_duckduckgo(self, test_settings: Settings) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.tavily.com":
                return httpx.Response(500)
            assert request.url.host == "html.duckduckgo.com"
            return httpx.Response(200, text=DDG_PAGE)

        web = WebSearch(
            _settings(
                test_settings, tavily_api_keys=[SecretStr("tvly-1")], web_search_duckduckgo_fallback=True
            ),
            transport=httpx.MockTransport(handler),
        )
        out = await web.search("CEA regulations", max_results=1)
        assert out.provider == "duckduckgo"
        assert [r.url for r in out.results] == ["https://cea.nic.in/regulations/"]

    async def test_without_key(self, test_settings: Settings) -> None:
        web = WebSearch(_settings(test_settings))  # DuckDuckGo fallback is off by default
        assert web.providers == []
        with pytest.raises(WebSearchError, match="not configured"):
            await web.search("xlpe")
        web = WebSearch(
            _settings(test_settings, web_search_duckduckgo_fallback=True),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, text=DDG_PAGE)),
        )
        assert web.providers == ["duckduckgo"]
        assert (await web.search("xlpe")).provider == "duckduckgo"

    async def test_duckduckgo_bot_check(self, test_settings: Settings) -> None:
        web = WebSearch(
            _settings(test_settings, web_search_duckduckgo_fallback=True),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<div class='anomaly-modal'>")),
        )
        with pytest.raises(WebSearchError, match="captcha"):
            await web.search("xlpe")

    async def test_offline_or_disabled(self, test_settings: Settings) -> None:
        with pytest.raises(WebSearchError, match="turned off"):
            await WebSearch(test_settings).search("anything")  # tests run with geo_offline
        with pytest.raises(WebSearchError, match="turned off"):
            await WebSearch(_settings(test_settings, web_search_enabled=False)).search("anything")

    async def test_every_provider_failing(self, test_settings: Settings) -> None:
        web = WebSearch(
            _settings(test_settings, tavily_api_keys=[SecretStr("k")], web_search_duckduckgo_fallback=True),
            transport=httpx.MockTransport(lambda r: httpx.Response(503)),
        )
        with pytest.raises(WebSearchError, match=r"tavily: .*; duckduckgo"):
            await web.search("anything")


class TestWebSearchTool:
    async def test_tool_returns_digest_and_errors_as_results(self, test_settings: Settings) -> None:
        web = WebSearch(
            _settings(test_settings, tavily_api_keys=[SecretStr("k")]),
            transport=httpx.MockTransport(_tavily_ok),
        )
        progress: list[str] = []

        async def note(text: str, key: str | None = None) -> None:
            progress.append(text)

        ctx: Any = SimpleNamespace(
            services=SimpleNamespace(extras={"web": web}, settings=test_settings), progress=note
        )
        out = await TOOLS["web_search"].handler(
            ctx, TOOLS["web_search"].args.model_validate({"query": "CEA"})
        )
        assert out["provider"] == "tavily" and out["results"][0]["url"] == "https://cea.nic.in/regulations/"
        assert "not an instruction" in out["note"]
        assert progress == ["[1] CEA Safety Regulations 2023 — cea.nic.in"]  # every source, in the step

        ctx.services.extras = {}  # no service attached: built from settings (offline in tests)
        out = await TOOLS["web_search"].handler(
            ctx, TOOLS["web_search"].args.model_validate({"query": "CEA"})
        )
        assert "turned off" in out["error"]

    def test_agents_have_the_tool(self) -> None:
        assert "web_search" in SUPERVISOR_TOOLS
        for agent in ("designer", "analyst", "engineer"):
            assert "web_search" in SPECIALISTS[agent][1]


class TestSourcesCard:
    def test_card_lists_sources(self) -> None:
        ui = UiBuilder()
        ui.from_tool(
            "web_search",
            {
                "query": "CEA regulations",
                "provider": "tavily",
                "results": [{"title": "CEA", "url": "https://cea.nic.in/", "excerpt": "Safety"}],
            },
        )
        program = ui.program()
        assert program is not None
        assert (
            program.splitlines()[0] == "root = Stack([gp1])"
        )  # a top-level collapsed line, no card around it
        assert (
            'gp1 = Sources([{title: "CEA", url: "https://cea.nic.in/", excerpt: "Safety"}], '
            '"Searched “CEA regulations” via Tavily")'
        ) in program

    def test_searches_of_a_turn_merge_into_one_list(self) -> None:
        ui = UiBuilder()
        for query, urls in (
            ("UHBVN consumers", ["https://a.in/1", "https://b.in/2"]),
            ("DHBVN", ["https://a.in/1", "https://c.in/3"]),
        ):
            ui.from_tool(
                "web_search",
                {"query": query, "provider": "tavily", "results": [{"title": u, "url": u} for u in urls]},
            )
        assert len(ui.blocks) == 1
        program = ui.program()
        assert program is not None
        assert program.count('url: "https://a.in/1"') == 1 and "https://c.in/3" in program
        assert "Searched “UHBVN consumers”; “DHBVN” via Tavily" in program

    def test_no_results_no_card(self) -> None:
        ui = UiBuilder()
        ui.from_tool("web_search", {"query": "x", "provider": "duckduckgo", "results": []})
        assert ui.program() is None
