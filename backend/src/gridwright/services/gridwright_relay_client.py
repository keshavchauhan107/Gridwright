"""Single-attempt client for the optional Relay summary pilot."""

import asyncio

import httpx

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError


async def relay_summary(
    settings: Settings, prompt: str, transcript: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> str:
    if not settings.relay_url or not settings.relay_api_key:
        raise DependencyUnavailableError("Relay is not configured")
    headers = {
        "Authorization": f"Bearer {settings.relay_api_key.get_secret_value()}",
        "X-Free-Only": str(settings.llm_free_only).lower(),
        "X-Local-Only": "true",
    }
    body = {
        "model": "summary",
        "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": transcript}],
    }
    try:
        async with (
            asyncio.timeout(settings.relay_timeout_seconds),
            httpx.AsyncClient(
                transport=transport, trust_env=False, timeout=settings.relay_timeout_seconds
            ) as client,
        ):
            response = await client.post(
                settings.relay_url.rstrip("/") + "/v1/chat/completions", json=body, headers=headers
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            if isinstance(content, str):
                return content.strip()
    except (httpx.HTTPError, TimeoutError, ValueError, TypeError, KeyError, IndexError):
        pass
    raise DependencyUnavailableError("Relay summary unavailable")
