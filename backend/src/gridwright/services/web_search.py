"""Web search for the agents: Tavily (search API made for LLM agents) with DuckDuckGo as a key-less fallback.

The agent gets a compact digest (title, URL, a short excerpt per result), never whole pages, and cites the URLs in its
answer. Results are cached for a while so a repeated question does not spend another search.

Providers are tried in order: Tavily when a key is set (keys rotate; a key that answers 401/429/432/433 cools down),
then, when GRIDWRIGHT_WEB_SEARCH_DUCKDUCKGO_FALLBACK is on, DuckDuckGo's HTML endpoint. That one needs no key but is
unofficial and often answers automated clients with a bot check, so it is off by default.
"""

from __future__ import annotations

import html
import re
import time
from dataclasses import asdict, dataclass
from typing import Any, Literal
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from gridwright.config import Settings
from gridwright.core.logging import get_logger

log = get_logger(__name__)

TAVILY_URL = "https://api.tavily.com/search"
DDG_URL = "https://html.duckduckgo.com/html/"
EXCERPT_CHARS = 500
ANSWER_CHARS = 800
CACHE_SECONDS = 15 * 60
CACHE_SIZE = 128

Topic = Literal["general", "news"]


@dataclass(frozen=True)
class WebResult:
    title: str
    url: str
    excerpt: str
    published: str | None = None


@dataclass
class WebSearchResponse:
    query: str
    provider: str
    results: list[WebResult]
    answer: str | None = None  # Tavily's short summary of the results, when asked for

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "query": self.query,
            "provider": self.provider,
            "results": [{k: v for k, v in asdict(r).items() if v} for r in self.results],
        }
        if self.answer:
            out["answer"] = self.answer
        return out


class WebSearchError(RuntimeError):
    pass


class WebSearch:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self.client = httpx.AsyncClient(
            timeout=settings.web_search_timeout_seconds,
            transport=transport,
            headers={"User-Agent": settings.osm_user_agent, "Accept-Language": "en"},
            follow_redirects=True,
        )
        self._cooldown: dict[str, float] = {}  # Tavily key -> monotonic time it may be used again
        self._next_key = 0
        self._cache: dict[tuple[Any, ...], tuple[float, WebSearchResponse]] = {}

    async def close(self) -> None:
        await self.client.aclose()

    @property
    def enabled(self) -> bool:
        return self.settings.web_search_enabled and not self.settings.geo_offline

    @property
    def providers(self) -> list[str]:
        names = ["tavily"] if self.settings.tavily_api_keys else []
        return [*names, "duckduckgo"] if self.settings.web_search_duckduckgo_fallback else names

    async def search(
        self,
        query: str,
        *,
        max_results: int | None = None,
        topic: Topic = "general",
        days: int | None = None,
        include_domains: list[str] | None = None,
        exclude_domains: list[str] | None = None,
    ) -> WebSearchResponse:
        query = query.strip()
        if not query:
            raise WebSearchError("Empty search query")
        if not self.enabled:
            raise WebSearchError(
                "Web search is turned off (GRIDWRIGHT_WEB_SEARCH_ENABLED or GRIDWRIGHT_GEO_OFFLINE)"
            )
        if not self.providers:
            raise WebSearchError(
                "Web search is not configured: add a Tavily key (GRIDWRIGHT_TAVILY_API_KEYS or "
                "GRIDWRIGHT_TAVILY_API_KEYS_FILE in backend/.env)"
            )
        n = max(1, min(max_results or self.settings.web_search_max_results, 10))
        include, exclude = _domains(include_domains), _domains(exclude_domains)
        key = (query.lower(), n, topic, days, tuple(include), tuple(exclude))
        if (hit := self._cache.get(key)) and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1]
        errors: list[str] = []
        for provider in self.providers:
            try:
                if provider == "tavily":
                    response = await self._tavily(query, n, topic, days, include, exclude)
                else:
                    response = await self._duckduckgo(query, n, include, exclude)
            except (httpx.HTTPError, WebSearchError, ValueError) as exc:
                log.warning("web search provider failed", provider=provider, error=str(exc)[:200])
                errors.append(f"{provider}: {(str(exc).splitlines() or [type(exc).__name__])[0][:160]}")
                continue
            if len(self._cache) >= CACHE_SIZE:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = (time.monotonic(), response)
            return response
        raise WebSearchError("Web search failed (" + "; ".join(errors) + ")")

    # ------------------------------------------------------------------ Tavily
    def _tavily_key(self) -> str:
        keys = [k.get_secret_value() for k in self.settings.tavily_api_keys]
        now = time.monotonic()
        for i in range(len(keys)):
            candidate = keys[(self._next_key + i) % len(keys)]
            if self._cooldown.get(candidate, 0.0) <= now:
                self._next_key = (self._next_key + i + 1) % len(keys)
                return candidate
        raise WebSearchError("every Tavily key is cooling down (rate limit or quota)")

    async def _tavily(
        self, query: str, n: int, topic: Topic, days: int | None, include: list[str], exclude: list[str]
    ) -> WebSearchResponse:
        body: dict[str, Any] = {
            "query": query,
            "max_results": n,
            "topic": topic,
            "search_depth": self.settings.web_search_depth,
            "include_answer": True,
        }
        if days and topic == "news":
            body["days"] = days
        if include:
            body["include_domains"] = include
        if exclude:
            body["exclude_domains"] = exclude
        for _ in self.settings.tavily_api_keys:  # a key that is refused cools down and the next one is asked
            api_key = self._tavily_key()
            r = await self.client.post(TAVILY_URL, json=body, headers={"Authorization": f"Bearer {api_key}"})
            if r.status_code not in (
                401,
                403,
                429,
                432,
                433,
            ):  # bad key, rate limit, plan or pay-as-you-go limit
                break
            self._cooldown[api_key] = time.monotonic() + self.settings.web_search_key_cooldown_seconds
            log.warning("Tavily key refused", status=r.status_code, key=api_key[-4:])
        else:
            raise WebSearchError(f"Tavily answered {r.status_code} for every key")
        r.raise_for_status()
        data = r.json()
        results = [
            WebResult(
                title=_clean(item.get("title") or item.get("url", ""), 200),
                url=item.get("url", ""),
                excerpt=_clean(item.get("content", ""), EXCERPT_CHARS),
                published=item.get("published_date") or None,
            )
            for item in data.get("results", [])
            if item.get("url")
        ][:n]
        answer = _clean(data.get("answer") or "", ANSWER_CHARS) or None
        return WebSearchResponse(query, "tavily", results, answer)

    # ------------------------------------------------------------------ DuckDuckGo (no key)
    async def _duckduckgo(
        self, query: str, n: int, include: list[str], exclude: list[str]
    ) -> WebSearchResponse:
        q = query
        if include:
            q += " (" + " OR ".join(f"site:{d}" for d in include) + ")"
        q += "".join(f" -site:{d}" for d in exclude)
        r = await self.client.post(DDG_URL, data={"q": q, "kl": "in-en"})
        r.raise_for_status()
        results = parse_duckduckgo(r.text)[:n]
        if not results and "anomaly" in r.text.lower():
            raise WebSearchError("DuckDuckGo asked for a captcha (too many searches)")
        return WebSearchResponse(query, "duckduckgo", results)


_DDG_LINK = re.compile(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_DDG_SNIPPET = re.compile(r'class="result__snippet"[^>]*>(.*?)</(?:a|div|td)>', re.S)
_TAGS = re.compile(r"<[^>]+>")


def parse_duckduckgo(page: str) -> list[WebResult]:
    """Results of DuckDuckGo's HTML page (html.duckduckgo.com); ads and redirect wrappers removed."""
    out: list[WebResult] = []
    blocks = page.split("result__body")[1:] or [page]  # class="links_main links_deep result__body"
    for block in blocks:
        link = _DDG_LINK.search(block)
        if not link:
            continue
        url = _ddg_target(html.unescape(link.group(1)))
        if not url or "duckduckgo.com/y.js" in url:  # sponsored result
            continue
        snippet = _DDG_SNIPPET.search(block)
        out.append(
            WebResult(
                title=_clean(_TAGS.sub("", link.group(2)), 200),
                url=url,
                excerpt=_clean(_TAGS.sub("", snippet.group(1)) if snippet else "", EXCERPT_CHARS),
            )
        )
    return out


def _ddg_target(href: str) -> str:
    """DuckDuckGo wraps links as //duckduckgo.com/l/?uddg=<url>; return the real URL."""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if parsed.netloc.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        target = parse_qs(parsed.query).get("uddg", [""])[0]
        return unquote(target)
    return href if parsed.scheme in ("http", "https") else ""


def _clean(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _domains(values: list[str] | None) -> list[str]:
    out = []
    for v in values or []:
        host = urlparse(v if "//" in v else f"//{v}").netloc.lower().removeprefix("www.")
        if host and host not in out:
            out.append(host)
    return out
