"""LLM gateway: OpenAI-compatible chat completions with tool calling, over a self-hosted server, Google Gemini,
OpenRouter and Hugging Face.

* **Providers**: a self-hosted server (llama.cpp, ``GRIDWRIGHT_LOCAL_LLM_BASE_URL``) first when set, then Gemini
  (AI Studio's OpenAI-compatible endpoint), then OpenRouter, then Hugging Face Inference Providers
  (``router.huggingface.co``); any may be configured alone. A provider whose keys all fail, or that refuses the
  request, hands over to the next one.
* **Gemini**: each role has its own ordered model list. The free tier rate-limits every model separately, so a 429
  cools down that key+model only and the next model in the list answers. Gemini 3 tool calls carry a thought
  signature (``extra_content``) that is sent back with the call in the next request.
* **Key pool** per provider: several API keys are rotated round-robin. A key that returns 401/402/403/429 is put
  on cooldown (honouring ``Retry-After``), 5xx and timeouts are retried on the next key with back-off.
* **Model routing**: callers ask for a role (``planner``, ``fast``, ``vision`` or ``voice``); OpenRouter gets the
  role's model plus its fallbacks in its ``models`` list; Hugging Face gets one model per call, the next one when a
  model is refused. A model picked in the chat goes first only when it is one of the configured models.
* **Free models only** (``GRIDWRIGHT_LLM_FREE_ONLY``): every model that is not free is dropped from every role, so
  a paid model is never called (docs/voice-agent.md section 10).
* **Request shaping** from the capability registry (``llm.capabilities``): audio, video and images go only to
  models that take them (left out when none does), strict JSON only where supported, ``reasoning`` per role.
* **Free allowance** (``llm.allowance``): free OpenRouter requests are counted per key and held back before
  OpenRouter's per-minute and per-day limits; ``FreeAllowanceError`` says so.
* **Usage tracking** per key and model for cost visibility; each call is traced while it runs (``llm.trace``).
* ``ScriptedLLM`` replays canned responses for deterministic tests and agent evals.
"""

from __future__ import annotations

import asyncio
import contextvars
import itertools
import json
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import httpx

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.core.logging import get_logger
from gridwright.llm.allowance import ALLOWANCE_PREFIX, FreeAllowance, FreeAllowanceError
from gridwright.llm.capabilities import CapabilityRegistry, is_free_model, media_kinds, strip_media
from gridwright.llm.trace import CallTrace, LlmTracer

log = get_logger(__name__)
UsageSink = Callable[[dict[str, Any]], Awaitable[None]]  # receives one record per completion
# Streaming: receives the whole reply text so far after every chunk (it starts again from "" on a retry).
TextSink = Callable[[str], Awaitable[None]]
Role = Literal["planner", "fast", "vision", "voice", "voice_text", "voice_look"]
ROLES: tuple[Role, ...] = ("planner", "fast", "vision", "voice", "voice_text", "voice_look")
# Roles a model picked in the chat does not change: photos keep the vision order, the voice agent its own models.
_FIXED_ROLES = ("vision", "voice", "voice_text", "voice_look")

#: The model the user picked for the current chat turn, as ``"<provider>::<model>"``; ``None`` = automatic (the
#: configured order). Set for the duration of a turn by the chat service; the gateway tries that model first and
#: falls back to the usual order when it fails, so a turn still gets an answer.
PREFERRED_MODEL: contextvars.ContextVar[str | None] = contextvars.ContextVar("PREFERRED_MODEL", default=None)

#: Models that answered during the current chat turn (``"<provider>::<model>"``, in order). The chat service puts a
#: fresh list here per turn; the turn's child tasks share the same list object, so every call is recorded.
TURN_MODELS: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar("TURN_MODELS", default=None)


def _note_model(name: str) -> None:
    used = TURN_MODELS.get()
    if used is not None:
        used.append(name)


#: Errors meaning the server could not be reached at all (not a refusal or a busy model).
_UNREACHABLE = re.compile(
    r"ConnectError|ConnectTimeout|connection attempts failed|Name or service not known|getaddrinfo", re.I
)

_PROVIDER_LABEL = {
    "local": "Local server",
    "gemini": "Google Gemini",
    "openrouter": "OpenRouter",
    "huggingface": "Hugging Face",
}
Message = dict[str, Any]
_AFFORDABLE = re.compile(r"can only afford (\d+)")
_MIN_AFFORDABLE_TOKENS = 512  # below this a reply is likely truncated; treat as out of credit
_RETRY_DELAY = re.compile(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"')  # Google's RetryInfo in a 429 body


def _reset_in(headers: httpx.Headers, default: float = 60.0) -> float:
    """Seconds until OpenRouter's rate limit resets (``X-RateLimit-Reset``, epoch milliseconds), within 1-120 s."""
    raw = headers.get("X-RateLimit-Reset", "")
    if raw.isdigit():
        return min(120.0, max(1.0, int(raw) / 1000 - time.time()))
    return default


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str = ""
    # Provider fields returned with the call, echoed back unchanged (Gemini's thought signature, extra_content).
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class LLMResponse:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    model: str = ""
    finish_reason: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    provider: str = ""  # openrouter | huggingface (empty for scripted replies)
    # The model's own reasoning when the provider returns it (OpenRouter ``reasoning``, ``reasoning_content``,
    # or <think> tags); shown in the chat's step list, never sent back to the model.
    reasoning: str = ""

    def as_message(self) -> Message:
        msg: Message = {"role": "assistant", "content": self.content or None}
        if self.tool_calls:
            msg["tool_calls"] = [
                {
                    **c.extra,
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": c.raw_arguments or json.dumps(c.arguments)},
                }
                for c in self.tool_calls
            ]
        return msg


class LLMClient(Protocol):
    async def chat(
        self,
        messages: Sequence[Message],
        *,
        tools: list[dict[str, Any]] | None = None,
        role: Role = "planner",
        temperature: float | None = None,
        json_schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        on_text: TextSink | None = None,
    ) -> LLMResponse: ...


def parse_arguments(raw: str | dict[str, Any] | None) -> dict[str, Any]:
    """Tolerant JSON parsing of tool arguments (models sometimes wrap or truncate JSON)."""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`").split("\n", 1)[-1]
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return {"_raw": raw}
        try:
            value = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return {"_raw": raw}
    return value if isinstance(value, dict) else {"value": value}


@dataclass
class _KeyState:
    key: str
    cooldown_until: float = 0.0
    failures: int = 0
    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


class KeyPool:
    def __init__(self, keys: Sequence[str], cooldown_s: float = 60.0, provider: str = "OpenRouter") -> None:
        if not keys:
            raise DependencyUnavailableError(f"No {provider} API keys configured")
        self.provider = provider
        self.states = [_KeyState(k) for k in keys]
        self.cooldown_s = cooldown_s
        self._cycle = itertools.cycle(range(len(self.states)))
        # (key, model) -> cooldown end, for providers that rate-limit each model separately
        self.model_cooldowns: dict[tuple[str, str], float] = {}

    def acquire(self, now: float | None = None, model: str | None = None) -> _KeyState | None:
        """The next usable key; with ``model``, also skip keys whose limit for that model is exhausted."""
        now = now or time.monotonic()
        for _ in range(len(self.states)):
            state = self.states[next(self._cycle)]
            if state.cooldown_until <= now and (
                model is None or self.model_cooldowns.get((state.key, model), 0.0) <= now
            ):
                return state
        return None

    def model_available(self, model: str, now: float | None = None) -> bool:
        """Some key still has quota for ``model`` (key-wide cooldowns are not a per-model limit)."""
        now = now or time.monotonic()
        return any(self.model_cooldowns.get((s.key, model), 0.0) <= now for s in self.states)

    def penalise_model(self, state: _KeyState, model: str, seconds: float | None = None) -> None:
        self.model_cooldowns[(state.key, model)] = time.monotonic() + (seconds or self.cooldown_s)

    def soonest_available_in(self, now: float | None = None) -> float:
        now = now or time.monotonic()
        return max(0.0, min(s.cooldown_until for s in self.states) - now)

    def penalise(self, state: _KeyState, seconds: float | None = None) -> None:
        state.failures += 1
        state.cooldown_until = time.monotonic() + (
            seconds or self.cooldown_s * min(2 ** (state.failures - 1), 16)
        )

    def reward(self, state: _KeyState, usage: dict[str, int]) -> None:
        state.failures = 0
        state.requests += 1
        state.prompt_tokens += usage.get("prompt_tokens", 0)
        state.completion_tokens += usage.get("completion_tokens", 0)

    def stats(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        return [
            {
                "key": f"...{s.key[-4:]}",
                "requests": s.requests,
                "prompt_tokens": s.prompt_tokens,
                "completion_tokens": s.completion_tokens,
                "cooling_down_s": round(max(0.0, s.cooldown_until - now)),
            }
            for s in self.states
        ]


class _ModelRejectedError(Exception):
    """The provider refused this model or request (400/404/422): the next model may accept it."""


class _CreditShortError(Exception):
    """Every key failed, but ``key`` can afford a reply of ``affordable`` tokens (kept as a last resort)."""

    def __init__(self, message: str, key: _KeyState, affordable: int) -> None:
        super().__init__(message)
        self.key = key
        self.affordable = affordable


@dataclass
class Provider:
    """One OpenAI-compatible endpoint with its key pool and the models it serves per role."""

    name: str  # openrouter | huggingface
    client: httpx.AsyncClient
    pool: KeyPool
    models: dict[str, list[str]]  # role -> primary model, then fallbacks
    routes_models: bool = False  # OpenRouter tries the ``models`` list itself; others get one model per call
    headers: dict[str, str] = field(default_factory=dict)
    # A single self-hosted server answers a 5xx the same way again (e.g. llama.cpp failing to parse the model's
    # tool call), and each attempt can take minutes on a CPU: move on to the next provider instead.
    retry_server_errors: bool = True
    # Rate limits apply per model (Gemini free tier): a 429 cools down that key+model and the next model answers.
    rate_limits_per_model: bool = False
    extra_body: dict[str, Any] = field(default_factory=dict)  # provider-specific request fields
    min_max_tokens: int = 0  # raise the output cap to at least this (thinking tokens count against it)
    # role -> free models: a 402 (credit used up) retries the same key with these instead of cooling it down
    free_models: dict[str, list[str]] = field(default_factory=dict)


def _role_models(
    primary: str, fallbacks: Sequence[str], keep: Callable[[str], bool] | None = None
) -> list[str]:
    """The role's model, then its fallbacks, at most 3; with ``keep``, only the models it keeps (filtered before
    the cut, so free-only mode keeps three free models when the configured primary is paid)."""
    models = [primary, *[m for m in fallbacks if m != primary]]
    return [m for m in models if keep is None or keep(m)][:3]


def _keep_free(providers: Sequence[Provider], configured: Sequence[str] = ()) -> None:
    """``GRIDWRIGHT_LLM_FREE_ONLY``: drop every model that is not free from every role (a local server is free).

    ``configured``: the OpenRouter and Hugging Face models of the settings, already filtered when the role lists
    were built; named in the log line too."""
    for p in providers:
        if p.name == "local":
            continue
        lists = [*p.models.values(), *p.free_models.values()]
        if p.name in ("openrouter", "huggingface"):
            lists.append(list(configured))
        dropped = sorted({m for models in lists for m in models if not is_free_model(m)})
        p.models = {role: [m for m in models if is_free_model(m)] for role, models in p.models.items()}
        p.free_models = {
            role: [m for m in models if is_free_model(m)] for role, models in p.free_models.items()
        }
        if dropped:
            log.warning("llm free-only: paid models left out", provider=p.name, models=dropped)


def build_providers(settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> list[Provider]:
    """The configured providers, in llm_provider_order (default: OpenRouter, local, Gemini, Hugging Face)."""
    providers = []
    timeout = settings.llm_timeout_seconds
    free_only = bool(getattr(settings, "llm_free_only", False))
    if settings.local_llm_base_url:
        model = settings.local_llm_model
        key = settings.local_llm_api_key.get_secret_value() if settings.local_llm_api_key else "none"
        providers.append(
            Provider(
                name="local",
                client=httpx.AsyncClient(
                    base_url=settings.local_llm_base_url.rstrip("/"),
                    # CPU inference may take minutes to answer, but a server that is not there must fail at
                    # once: connecting gets a few seconds only.
                    timeout=httpx.Timeout(
                        settings.local_llm_timeout_seconds, connect=settings.llm_connect_timeout_seconds
                    ),
                    transport=transport,
                ),
                pool=KeyPool([key], settings.llm_key_cooldown_seconds, provider="local LLM"),
                retry_server_errors=False,
                # No vision model: vision calls go straight to the next provider.
                models={
                    "planner": [model],
                    "fast": [model],
                    "vision": [model] if settings.local_llm_vision else [],
                    "voice": [model],  # text only: audio is left out for it (capabilities unknown = kept)
                    "voice_text": [model],
                    "voice_look": [model] if settings.local_llm_vision else [],
                },
            )
        )
    if settings.gemini_api_keys:
        effort = settings.gemini_reasoning_effort
        providers.append(
            Provider(
                name="gemini",
                client=httpx.AsyncClient(
                    base_url=settings.gemini_base_url.rstrip("/"),
                    timeout=httpx.Timeout(timeout, connect=settings.llm_connect_timeout_seconds),
                    transport=transport,
                ),
                pool=KeyPool(
                    [k.get_secret_value() for k in settings.gemini_api_keys],
                    settings.llm_key_cooldown_seconds,
                    provider="Gemini",
                ),
                models={
                    "planner": list(settings.gemini_models_planner),
                    "fast": list(settings.gemini_models_fast),
                    "vision": list(settings.gemini_models_vision),
                    "voice": list(settings.gemini_models_fast),  # Gemini flash models take audio
                    "voice_text": list(settings.gemini_models_fast),
                    "voice_look": list(settings.gemini_models_vision),
                },
                rate_limits_per_model=True,
                extra_body={"reasoning_effort": effort} if effort else {},
                min_max_tokens=settings.gemini_min_max_tokens,
            )
        )
    if settings.openrouter_api_keys:
        vision = settings.llm_model_vision or settings.llm_model_planner
        fallbacks = settings.llm_fallback_models
        keep = is_free_model if free_only else None
        providers.append(
            Provider(
                name="openrouter",
                client=httpx.AsyncClient(
                    base_url=settings.openrouter_base_url.rstrip("/"),
                    timeout=httpx.Timeout(timeout, connect=settings.llm_connect_timeout_seconds),
                    transport=transport,
                ),
                pool=KeyPool(
                    [k.get_secret_value() for k in settings.openrouter_api_keys],
                    settings.llm_key_cooldown_seconds,
                    provider="OpenRouter",
                ),
                models={
                    "planner": _role_models(settings.llm_model_planner, fallbacks, keep),
                    "fast": _role_models(settings.llm_model_fast, fallbacks, keep),
                    "vision": _role_models(vision, fallbacks, keep),
                    "voice": _role_models(settings.llm_model_voice, fallbacks, keep),
                    "voice_text": _role_models(settings.llm_model_voice_text, fallbacks, keep),
                    # without the general fallbacks: a model that hangs on pictures would hold up the others
                    "voice_look": [m for m in settings.llm_models_voice_look if keep is None or keep(m)][:3],
                },
                routes_models=True,
                headers={"HTTP-Referer": "https://gridplan.local", "X-Title": "Gridwright"},
                free_models={
                    "planner": list(settings.llm_free_models)[:3],
                    "fast": list(settings.llm_free_models)[:3],
                    "vision": list(settings.llm_free_models_vision)[:3],
                    "voice": list(settings.llm_free_models)[:3],
                    "voice_text": list(settings.llm_free_models)[:3],
                    "voice_look": list(settings.llm_free_models_vision)[:3],
                },
            )
        )
    if settings.huggingface_api_keys:
        fallbacks = settings.huggingface_fallback_models
        keep = is_free_model if free_only else None
        providers.append(
            Provider(
                name="huggingface",
                client=httpx.AsyncClient(
                    base_url=settings.huggingface_base_url.rstrip("/"),
                    timeout=httpx.Timeout(timeout, connect=settings.llm_connect_timeout_seconds),
                    transport=transport,
                ),
                pool=KeyPool(
                    [k.get_secret_value() for k in settings.huggingface_api_keys],
                    settings.llm_key_cooldown_seconds,
                    provider="Hugging Face",
                ),
                models={
                    "planner": _role_models(settings.huggingface_model_planner, fallbacks, keep),
                    "fast": _role_models(settings.huggingface_model_fast, fallbacks, keep),
                    "vision": _role_models(settings.huggingface_model_vision, fallbacks, keep),
                    "voice": _role_models(settings.huggingface_model_fast, fallbacks, keep),
                    "voice_text": _role_models(settings.huggingface_model_fast, fallbacks, keep),
                    "voice_look": _role_models(settings.huggingface_model_vision, fallbacks, keep),
                },
            )
        )
    if not providers:
        raise DependencyUnavailableError(
            "No LLM configured (GRIDWRIGHT_LOCAL_LLM_BASE_URL, GRIDWRIGHT_GEMINI_API_KEYS,"
            " GRIDWRIGHT_OPENROUTER_API_KEYS or GRIDWRIGHT_HUGGINGFACE_API_KEYS)"
        )
    if free_only:
        configured = [
            settings.llm_model_planner,
            settings.llm_model_fast,
            settings.llm_model_vision or settings.llm_model_planner,
            settings.llm_model_voice,
            settings.llm_model_voice_text,
            *settings.llm_models_voice_look,
            *settings.llm_fallback_models,
        ]
        _keep_free(providers, configured)
    order = settings.llm_providers  # GRIDWRIGHT_LLM_PROVIDER_ORDER
    return sorted(providers, key=lambda p: order.index(p.name))


class LLMGateway:
    """Chat completions over the configured providers, in llm_provider_order (default: OpenRouter first).

    A provider is left for the next one when all its keys fail (rejected, out of credit, rate limited,
    unreachable) or it refuses the request. With a fallback configured, an OpenRouter key that can only afford
    a shortened reply counts as failed, so the request gets its full output on the next provider instead;
    when every provider then fails, that key is asked again for the shortened reply.
    """

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        usage_sink: UsageSink | None = None,
        tracer: LlmTracer | None = None,
    ) -> None:
        self.settings = settings
        self.tracer = tracer  # running and recent calls with their text, for /usage
        self.usage_sink = usage_sink  # e.g. the llm_call table (store.postgres_rules.PostgresLlmCallLog)
        self.providers = build_providers(settings, transport)
        # provider name -> monotonic time until which it is skipped (it could not be reached at all)
        self._unreachable: dict[str, float] = {}
        self._skip_unreachable_s = float(getattr(settings, "llm_unreachable_skip_seconds", 60.0))
        self.usage_by_model: dict[str, dict[str, int]] = {}
        openrouter = any(p.name == "openrouter" for p in self.providers)
        # What each OpenRouter model accepts; read in the background at start-up (services.extensions).
        self.capabilities = CapabilityRegistry(
            settings.workspace_file.with_name("llm-models.json") if openrouter else None,
            ttl_hours=settings.llm_capabilities_ttl_hours if openrouter else 0.0,
            base_url=settings.openrouter_base_url,
            transport=transport,
        )
        self._free: dict[str, FreeAllowance] = {}  # key -> its free-model allowance
        self._reasoning_required: set[str] = set()  # models whose endpoint refuses reasoning off

    @property
    def pool(self) -> KeyPool:
        """The first provider's keys."""
        return self.providers[0].pool

    def key_stats(self) -> list[dict[str, Any]]:
        free = getattr(self, "_free", {})
        return [
            {"provider": p.name, **s, **(free[state.key].stats() if state.key in free else {})}
            for p in self.providers
            for state, s in zip(p.pool.states, p.pool.stats(), strict=True)
        ]

    def accepts(self, role: Role, kind: str) -> bool | None:
        """Whether the role's first model takes input ``kind`` (image, audio, video); None when unknown.

        The voice agent asks this before attaching the utterance audio: a model that cannot hear gets Whisper's
        text instead (docs/voice-agent.md section 10)."""
        model = next((p.models[role][0] for p in self.providers if p.models.get(role)), None)
        if model is None:
            return False
        return self.capabilities.accepts(model, kind)

    def _allowance(self, key: str) -> FreeAllowance:
        allowance = self._free.get(key)
        if allowance is None:
            allowance = self._free[key] = FreeAllowance(
                getattr(self.settings, "llm_free_rpm", 0), getattr(self.settings, "llm_free_rpd", 0)
            )
        return allowance

    def _counts_as_free(self, provider: Provider, body: dict[str, Any]) -> bool:
        """A request to a free OpenRouter model while the budget guard is on."""
        guarded = (
            getattr(self.settings, "llm_free_rpm", 0) > 0 or getattr(self.settings, "llm_free_rpd", 0) > 0
        )
        return guarded and provider.name == "openrouter" and is_free_model(str(body.get("model", "")))

    async def close(self) -> None:
        for p in self.providers:
            await p.client.aclose()

    def _models(self, role: Role, provider: Provider | None = None) -> list[str]:
        return (provider or self.providers[0]).models[role]

    def available_models(self) -> list[dict[str, str]]:
        """The chat models the user can pick: every configured provider's planner and fast models, in order."""
        out: list[dict[str, str]] = []
        seen: set[str] = set()
        for p in self.providers:
            for model in [*p.models["planner"], *p.models["fast"], *p.free_models.get("planner", [])]:
                key = f"{p.name}::{model}"
                if key in seen:
                    continue
                seen.add(key)
                out.append(
                    {
                        "id": key,
                        "provider": p.name,
                        "provider_label": _PROVIDER_LABEL.get(p.name, p.name),
                        "model": model,
                    }
                )
        return out

    def _ordered(self, role: Role) -> list[tuple[Provider, list[str]]]:
        """Providers and their models for ``role``: the turn's picked model first (vision keeps the usual order).

        Only a configured model can be picked (one of :meth:`available_models`): any other pick, such as a paid
        model remembered by the browser while ``GRIDWRIGHT_LLM_FREE_ONLY`` is on, is ignored."""
        order = [(p, list(p.models.get(role, []))) for p in self.providers]
        pick = PREFERRED_MODEL.get()
        if not pick or role in _FIXED_ROLES or "::" not in pick:
            return order
        if pick not in {m["id"] for m in self.available_models()}:
            log.warning("llm picked model is not configured; using the usual order", model=pick)
            return order
        name, model = pick.split("::", 1)
        for i, (p, models) in enumerate(order):
            if p.name == name:
                order.insert(0, order.pop(i))
                order[0] = (p, [model, *[m for m in models if m != model]])
                break
        return order

    async def chat(
        self,
        messages: Sequence[Message],
        *,
        tools: list[dict[str, Any]] | None = None,
        role: Role = "planner",
        temperature: float | None = None,
        json_schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        on_text: TextSink | None = None,
    ) -> LLMResponse:
        """One completion. With ``on_text`` the reply is streamed (no read timeout on long answers)."""
        tracer: LlmTracer | None = getattr(self, "tracer", None)
        trace = tracer.start(role, messages, tools) if tracer else None
        try:
            result = await self._chat(
                messages,
                tools=tools,
                role=role,
                temperature=temperature,
                json_schema=json_schema,
                max_tokens=max_tokens,
                on_text=trace.watch(on_text) if trace and on_text else on_text,
                trace=trace,
            )
        except asyncio.CancelledError:
            if tracer and trace:
                tracer.cancelled(trace)
            raise
        except Exception as exc:
            if tracer and trace:
                tracer.failed(trace, str(exc) or type(exc).__name__)
            raise
        if tracer and trace:
            tracer.answered(trace, result)
        return result

    async def _chat(
        self,
        messages: Sequence[Message],
        *,
        tools: list[dict[str, Any]] | None,
        role: Role,
        temperature: float | None,
        json_schema: dict[str, Any] | None,
        max_tokens: int | None,
        on_text: TextSink | None,
        trace: CallTrace | None,
    ) -> LLMResponse:
        body: dict[str, Any] = {
            "messages": list(messages),
            "temperature": self.settings.llm_temperature if temperature is None else temperature,
            # Without a cap OpenRouter reserves credit for the model's full output window.
            "max_tokens": max_tokens or self.settings.llm_max_tokens,
        }
        if on_text is not None:
            body["stream"] = True
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if json_schema:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "result", "strict": True, "schema": json_schema},
            }
        if getattr(self.settings, "llm_free_only", False) and not any(
            p.models.get(role) for p in self.providers
        ):
            raise DependencyUnavailableError(
                f"No free model is configured for the {role} role (GRIDWRIGHT_LLM_FREE_ONLY is on): set "
                f"GRIDWRIGHT_LLM_MODEL_{role.upper()} or GRIDWRIGHT_LLM_FALLBACK_MODELS to a ':free' model"
            )
        reasoning: bool | None = getattr(self.settings, f"llm_reasoning_{role}", None)
        kinds = media_kinds(messages)
        started = time.monotonic()
        errors: list[str] = trace.attempts if trace else []
        allowance_used_up = False
        # (provider, request, models, key) whose key offered a shortened reply while a fallback remained
        short_credit: list[tuple[Provider, dict[str, Any], list[str], _KeyState]] = []
        ordered = self._ordered(role)
        for index, (provider, models) in enumerate(ordered):
            last = index == len(ordered) - 1
            if not models:  # this provider has no model for the role (a text-only local server and vision)
                errors.append(f"{provider.name}: no {role} model")
                continue
            down = self._unreachable.get(provider.name, 0.0) - time.monotonic()
            if down > 0:  # could not even connect a moment ago: do not wait for it again on every call
                errors.append(f"{provider.name}: unreachable, skipped for {down:.0f} s more")
                continue
            tried_at = time.monotonic()
            # OpenRouter routes between its models itself; elsewhere a refused model falls to the next one.
            attempts = [models] if provider.routes_models else [[m] for m in models]
            if provider.rate_limits_per_model:  # skip models whose free-tier limit is used up on every key
                attempts = [c for c in attempts if provider.pool.model_available(c[0])]
                if not attempts:
                    errors.append(f"{provider.name}: every {role} model is rate limited")
            for chosen in attempts:
                chosen, shaped, json_ok = self._shape(chosen, messages, kinds, json_schema is not None)
                request = {**body, **provider.extra_body, "model": chosen[0], "messages": shaped}
                if not json_ok:  # the model has no strict JSON mode: the prompt's own instructions must do
                    request.pop("response_format", None)
                required: set[str] = getattr(self, "_reasoning_required", set())
                if provider.name == "openrouter" and reasoning is not None and chosen[0] not in required:
                    request["reasoning"] = {"enabled": reasoning}
                if provider.min_max_tokens > request["max_tokens"]:
                    request["max_tokens"] = provider.min_max_tokens
                if provider.routes_models:
                    request["models"] = chosen
                elif on_text is not None:
                    request["stream_options"] = {"include_usage": True}
                if trace:
                    trace.trying(provider.name, chosen[0])
                try:
                    result = await self._complete(
                        provider,
                        request,
                        chosen,
                        on_text,
                        lower_cap=last,
                        next_model=chosen is not attempts[-1],
                        free=provider.free_models.get(role),
                    )
                except _ModelRejectedError as exc:
                    errors.append(f"{provider.name} {chosen[0]}: {exc}")
                    log.warning(
                        "llm model refused", provider=provider.name, model=chosen[0], error=str(exc)[:200]
                    )
                    continue
                except _CreditShortError as exc:
                    errors.append(f"{provider.name}: {exc}")
                    short_credit.append(
                        (provider, {**request, "max_tokens": exc.affordable}, chosen, exc.key)
                    )
                    break
                except DependencyUnavailableError as exc:
                    errors.append(f"{provider.name}: {exc}")
                    allowance_used_up = allowance_used_up or isinstance(exc, FreeAllowanceError)
                    if _UNREACHABLE.search(str(exc)):
                        self._unreachable[provider.name] = time.monotonic() + self._skip_unreachable_s
                        log.warning(
                            "llm provider unreachable; skipping it for a while",
                            provider=provider.name,
                            skip_s=self._skip_unreachable_s,
                            ms=round((time.monotonic() - tried_at) * 1000),
                        )
                    break
                self._unreachable.pop(provider.name, None)
                result.provider = provider.name
                _note_model(f"{provider.name}::{result.model or chosen[0]}")
                log.info(
                    "llm call",
                    provider=provider.name,
                    model=result.model or chosen[0],
                    role=role,
                    ms=round((time.monotonic() - tried_at) * 1000),
                    total_ms=round((time.monotonic() - started) * 1000),
                    prompt_tokens=result.usage.get("prompt_tokens"),
                    completion_tokens=result.usage.get("completion_tokens"),
                )
                await self._record(result.model or chosen[0], role, started, result.usage, "ok", None)
                return result
            if not last:
                log.warning(
                    "llm provider failed; trying the next one", provider=provider.name, error=errors[-1][:300]
                )
        for provider, request, chosen, key in short_credit:  # a shortened reply beats none
            log.warning(
                "llm falling back to a shortened reply",
                provider=provider.name,
                max_tokens=request["max_tokens"],
            )
            try:
                result = await self._complete(provider, request, chosen, on_text, lower_cap=True, key=key)
            except (_ModelRejectedError, DependencyUnavailableError) as exc:
                errors.append(f"{provider.name} (shortened): {exc}")
                continue
            result.provider = provider.name
            _note_model(f"{provider.name}::{result.model or chosen[0]}")
            await self._record(result.model or chosen[0], role, started, result.usage, "ok", None)
            return result
        log.warning("llm call failed everywhere", role=role, ms=round((time.monotonic() - started) * 1000))
        message = "All LLM providers failed: " + " | ".join(errors) if errors else "No LLM provider available"
        model = next((p.models[role][0] for p in self.providers if p.models.get(role)), role)
        await self._record(model, role, started, {}, "error", message[:500])
        raise (FreeAllowanceError if allowance_used_up else DependencyUnavailableError)(message)

    def _shape(
        self, chosen: list[str], messages: Sequence[Message], kinds: set[str], wants_json: bool
    ) -> tuple[list[str], list[Message], bool]:
        """The models that can take the request's media, the messages to send them, and whether to ask for JSON.

        Models known not to take one of the media kinds are left out of ``chosen``; when that leaves none, the
        first model gets the messages without the parts it cannot take. Unknown models are kept as they are."""
        msgs = list(messages)
        caps = getattr(self, "capabilities", None)
        if caps is None:
            return chosen, msgs, True
        if kinds:
            fit = [m for m in chosen if all(caps.accepts(m, k) is not False for k in kinds)]
            if fit:
                chosen = fit
            else:
                missing = {k for k in kinds if caps.accepts(chosen[0], k) is False}
                log.warning(
                    "llm model cannot take these inputs; sending without them",
                    model=chosen[0],
                    left_out=sorted(missing),
                )
                msgs = strip_media(msgs, missing)
        json_ok = not wants_json or caps.supports_json(chosen[0]) is not False
        return chosen, msgs, json_ok

    async def _record(
        self, model: str, role: str, started: float, usage: dict[str, int], status: str, error: str | None
    ) -> None:
        if self.usage_sink is None:
            return
        try:
            await self.usage_sink(
                {
                    "model": model,
                    "purpose": role,
                    "prompt_tokens": int(usage.get("prompt_tokens", 0)),
                    "completion_tokens": int(usage.get("completion_tokens", 0)),
                    "total_tokens": int(usage.get("total_tokens", 0)),
                    "latency_ms": int((time.monotonic() - started) * 1000),
                    "status": status,
                    "error": error,
                }
            )
        except Exception:  # usage logging must never break a conversation
            log.warning("llm usage not recorded", model=model)

    async def _send(
        self, provider: Provider, state: _KeyState, body: dict[str, Any], on_text: TextSink | None
    ) -> tuple[int, str, httpx.Headers, dict[str, Any] | None]:
        """POST one completion: (status, error text, headers, completion JSON when successful)."""
        headers = {"Authorization": f"Bearer {state.key}", **provider.headers}
        client = provider.client
        if on_text is None:
            response = await client.post("/chat/completions", json=body, headers=headers)
            if response.status_code >= 400:
                return response.status_code, response.text, response.headers, None
            return response.status_code, "", response.headers, response.json()
        async with client.stream("POST", "/chat/completions", json=body, headers=headers) as response:
            if response.status_code >= 400:
                text = (await response.aread()).decode("utf-8", "replace")
                return response.status_code, text, response.headers, None
            content: list[str] = []
            model, finish = "", ""
            usage: dict[str, Any] = {}
            await on_text("")
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue  # SSE comments (": OPENROUTER PROCESSING") and blank lines
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    chunk = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if chunk.get("error") and not chunk.get("choices"):
                    return 502, json.dumps(chunk["error"])[:300], response.headers, None
                model = chunk.get("model") or model
                usage = chunk.get("usage") or usage
                for choice in chunk.get("choices") or []:
                    finish = choice.get("finish_reason") or finish
                    piece = (choice.get("delta") or {}).get("content")
                    if piece:
                        content.append(piece)
                        await on_text("".join(content))
        message = {"role": "assistant", "content": "".join(content)}
        data = {"model": model, "usage": usage, "choices": [{"message": message, "finish_reason": finish}]}
        return 200, "", response.headers, data

    async def _complete(
        self,
        provider: Provider,
        body: dict[str, Any],
        models: list[str],
        on_text: TextSink | None = None,
        *,
        lower_cap: bool = True,
        key: _KeyState | None = None,
        next_model: bool = False,
        free: list[str] | None = None,
    ) -> LLMResponse:
        """Try the provider's keys (``key`` first). ``lower_cap``: accept a shortened reply when credit is low.

        ``free``: models that need no credit; a 402 switches the request to them on the same key.
        """
        pool = provider.pool
        per_model = body["model"] if provider.rate_limits_per_model else None
        attempts = max(self.settings.llm_max_retries, len(pool.states))
        last_error = "no attempt made"
        retry_key: _KeyState | None = key  # a key that said it can afford a lower max_tokens
        short: tuple[_KeyState, int] | None = None  # the same, declined because another provider follows
        attempt = -1
        while True:
            state: _KeyState | None
            if retry_key is not None:
                state, retry_key = retry_key, None
            else:
                attempt += 1
                if attempt >= attempts:
                    break
                state = pool.acquire(model=per_model)
            if state is None:
                if per_model is not None and pool.acquire() is not None:
                    # A key is free, just not for this model (its limit is used up): try the next model.
                    raise _ModelRejectedError(f"rate limited ({last_error[:200]})")
                wait = pool.soonest_available_in()
                if wait > 30 or not lower_cap:  # another provider can answer now
                    break
                await asyncio.sleep(wait)
                continue
            is_free = self._counts_as_free(provider, body)
            if is_free:  # hold back before OpenRouter's free limits refuse (and count the attempt)
                allowance = self._allowance(state.key)
                slot = allowance.wait()
                if slot is None or slot > getattr(self.settings, "llm_free_wait_seconds", 5.0):
                    last_error = allowance.explain(slot)
                    continue
                if slot > 0:
                    await asyncio.sleep(slot)
                allowance.take()
            try:
                status, text, headers, data = await self._send(provider, state, body, on_text)
            except httpx.TransportError as exc:
                last_error = f"transport error: {type(exc).__name__} {exc}".rstrip()
                if per_model is not None and next_model and isinstance(exc, httpx.ReadTimeout):
                    # An overloaded model can hang instead of answering 503: the next model answers now.
                    pool.penalise_model(state, per_model, 120)
                    raise _ModelRejectedError(last_error) from exc
                pool.penalise(state, 5)
                await asyncio.sleep(min(2**attempt, 8) * 0.25)
                continue
            if status == 402 and "balance for audio" in text.lower():
                # OpenRouter takes audio input only with a balance of at least $0.50, free models included. The key
                # is fine for everything else: no cooldown; the caller can ask again without the audio.
                raise DependencyUnavailableError(
                    f"OpenRouter refused the audio input (balance too low): {text[:200]}"
                )
            if status == 402 and free and body["model"] not in free:
                # No credit for the paid models: this key answers at once with free models (no cooldown). The
                # switched request is kept, so the next keys go straight to the free models too.
                body = {**body, "model": free[0]}
                if provider.routes_models:
                    body["models"] = free[:3]
                models = free
                retry_key = state
                last_error = f"HTTP 402: {text[:200]}"
                log.warning(
                    "llm credit used up; using free models",
                    provider=provider.name,
                    model=free[0],
                    key=f"...{state.key[-4:]}",
                )
                continue
            if status == 402:
                # "...can only afford 3964": retry this key with a cap the balance covers.
                match = _AFFORDABLE.search(text)
                affordable = int(match.group(1)) - 64 if match else 0
                last_error = f"HTTP 402: {text[:200]}"
                if not lower_cap and _MIN_AFFORDABLE_TOKENS <= affordable < body["max_tokens"]:
                    short = short or (state, affordable)
                elif _MIN_AFFORDABLE_TOKENS <= affordable < body["max_tokens"]:
                    body = {**body, "max_tokens": affordable}
                    retry_key = state  # same key, free retry: the cap only ever goes down
                    log.warning(
                        "llm credit low; lowering max_tokens",
                        provider=provider.name,
                        max_tokens=affordable,
                        key=f"...{state.key[-4:]}",
                    )
                    continue
            if status == 429 and provider.name == "openrouter":
                low = text.lower()
                if is_free and "free-models-per-day" in low:  # the account's free requests for today are gone
                    self._allowance(state.key).use_up_today()
                    last_error = self._allowance(state.key).explain(None)
                    log.warning("llm free allowance used up for today", key=f"...{state.key[-4:]}")
                    continue
                if is_free and "free-models-per-min" in low:
                    self._allowance(state.key).block_for(_reset_in(headers))
                    last_error = self._allowance(state.key).explain(_reset_in(headers))
                    continue
                if "upstream" in low:
                    # The model's own provider is busy ("temporarily rate-limited upstream"), not this key: don't
                    # cool the key down (it would block every role for a minute); the next model or provider answers.
                    raise _ModelRejectedError(f"HTTP 429 upstream: {text[:200]}")
            if status == 400 and "reasoning" in body and "reasoning is mandatory" in text.lower():
                # This endpoint cannot turn reasoning off: ask again without the setting, and remember it.
                self._reasoning_required.add(str(body["model"]))
                body = {k: v for k, v in body.items() if k != "reasoning"}
                retry_key = state
                last_error = f"HTTP 400: {text[:200]}"
                continue
            if status == 429 and per_model is not None:
                delay = _RETRY_DELAY.search(text)
                retry_after = headers.get("Retry-After")
                seconds = float(delay.group(1)) if delay else None
                if seconds is None and retry_after and retry_after.isdigit():
                    seconds = float(retry_after)
                pool.penalise_model(state, per_model, seconds)
                last_error = f"HTTP 429: {text[:200]}"
                log.warning(
                    "llm model rate limited",
                    provider=provider.name,
                    model=per_model,
                    key=f"...{state.key[-4:]}",
                    retry_s=seconds,
                )
                continue
            if status in (401, 402, 403, 429):
                retry_after = headers.get("Retry-After")
                pool.penalise(state, float(retry_after) if retry_after and retry_after.isdigit() else None)
                last_error = f"HTTP {status}: {text[:200]}"
                log.warning(
                    "llm key rejected", provider=provider.name, status=status, key=f"...{state.key[-4:]}"
                )
                continue
            if status >= 500:
                last_error = f"HTTP {status}" + (f": {text[:200]}" if text else "")
                if per_model is not None and status == 503:
                    # "This model is currently experiencing high demand": another model answers now.
                    pool.penalise_model(state, per_model, 30)
                    raise _ModelRejectedError(last_error)
                if not provider.retry_server_errors:
                    break
                await asyncio.sleep(min(2**attempt, 8) * 0.25)
                continue
            if status >= 400:
                if not provider.routes_models and status in (400, 404, 422):
                    raise _ModelRejectedError(f"HTTP {status} {text[:300]}")
                raise DependencyUnavailableError(f"LLM request rejected: HTTP {status} {text[:300]}")
            assert data is not None
            if "error" in data and not data.get("choices"):
                last_error = str(data["error"])[:300]
                continue
            result = self._parse(data)
            pool.reward(state, result.usage)
            per_model = self.usage_by_model.setdefault(
                result.model or models[0], {"requests": 0, "tokens": 0}
            )
            per_model["requests"] += 1
            per_model["tokens"] += result.usage.get("total_tokens", 0)
            return result
        message = f"All {pool.provider} keys failed: {last_error}"
        if short is not None:
            raise _CreditShortError(message, *short)
        if last_error.startswith(ALLOWANCE_PREFIX):
            raise FreeAllowanceError(message)
        raise DependencyUnavailableError(message)

    @staticmethod
    def _parse(data: dict[str, Any]) -> LLMResponse:
        choice = data["choices"][0]
        message = choice.get("message") or {}
        calls = []
        for i, call in enumerate(message.get("tool_calls") or []):
            fn = call.get("function") or {}
            raw = fn.get("arguments") or ""
            calls.append(
                ToolCall(
                    id=call.get("id") or f"call_{i}",
                    name=fn.get("name", ""),
                    arguments=parse_arguments(raw),
                    raw_arguments=raw if isinstance(raw, str) else "",
                    extra={k: v for k, v in call.items() if k not in ("id", "type", "function", "index")},
                )
            )
        content = message.get("content") or ""
        if isinstance(content, list):  # some providers return content parts
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        content, reasoning = split_reasoning(content, message)
        return LLMResponse(
            content=content,
            reasoning=reasoning,
            tool_calls=calls,
            model=data.get("model", ""),
            finish_reason=choice.get("finish_reason") or "",
            usage=data.get("usage") or {},
        )


OpenRouterClient = LLMGateway  # the former name (OpenRouter only)

_THINK = re.compile(r"<think(?:ing)?>(.*?)(?:</think(?:ing)?>|\Z)", re.S | re.I)
MAX_REASONING_CHARS = 4000


def split_reasoning(content: str, message: dict[str, Any]) -> tuple[str, str]:
    """Answer text without the model's reasoning, and that reasoning (empty when the provider sent none).

    Sources: ``reasoning`` (OpenRouter), ``reasoning_content`` (DeepSeek, vLLM, llama.cpp, Hugging Face),
    the text of ``reasoning_details`` summaries (OpenRouter), and ``<think>`` blocks inside the content (Qwen,
    Kimi and other open models served without a reasoning parser)."""
    parts: list[str] = []
    for key in ("reasoning", "reasoning_content"):
        if isinstance(value := message.get(key), str) and value.strip():
            parts.append(value.strip())
    if not parts:
        for detail in message.get("reasoning_details") or []:
            if isinstance(detail, dict) and isinstance(
                text := detail.get("summary") or detail.get("text"), str
            ):
                parts.append(text.strip())
    if "<think" in content.lower():
        parts += [m.strip() for m in _THINK.findall(content) if m.strip()]
        content = _THINK.sub("", content).strip()
    reasoning = "\n\n".join(p for p in parts if p)
    if len(reasoning) > MAX_REASONING_CHARS:
        reasoning = reasoning[:MAX_REASONING_CHARS].rsplit(" ", 1)[0] + " …"
    return content, reasoning


ScriptStep = LLMResponse | Callable[[Sequence[Message], list[dict[str, Any]] | None], LLMResponse]


class ScriptedLLM:
    """Replays scripted responses (tests, evals, demos without keys)."""

    def __init__(self, steps: Sequence[ScriptStep]) -> None:
        self.steps = list(steps)
        self.calls: list[list[Message]] = []

    async def chat(
        self,
        messages: Sequence[Message],
        *,
        tools: list[dict[str, Any]] | None = None,
        role: Role = "planner",
        temperature: float | None = None,
        json_schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        on_text: TextSink | None = None,
    ) -> LLMResponse:
        self.calls.append(list(messages))
        if not self.steps:
            return LLMResponse(content="(script finished)")
        step = self.steps.pop(0)
        response = step(messages, tools) if callable(step) else step
        if on_text is not None:  # replay the reply in small chunks, as a stream would
            await on_text("")
            for end in range(40, len(response.content) + 40, 40):
                await on_text(response.content[:end])
        return response


def tool_call(tool_name: str, /, call_id: str | None = None, **arguments: Any) -> LLMResponse:
    """Helper for scripts: a response that calls one tool."""
    return LLMResponse(
        tool_calls=[
            ToolCall(
                id=call_id or f"call_{tool_name}",
                name=tool_name,
                arguments=arguments,
                raw_arguments=json.dumps(arguments),
            )
        ]
    )
