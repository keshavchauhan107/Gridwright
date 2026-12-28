"""Live tracing of LLM calls and tool runs, for the chat's ``/usage`` panel.

The ``llm_call`` table keeps the numbers of every call for good. This keeps what the table does not: the calls that
are running now, and for the latest calls the whole exchange (prompt, tools offered, reply, reasoning, tool calls,
time to the first token, providers that failed before one answered) and the chat turn each belongs to.

It lives in memory, is bounded, and starts empty with the app. Prompts hold network data and what users wrote, so
they are neither stored on disk nor sent to a tracing service.
"""

from __future__ import annotations

import contextvars
import itertools
import json
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

MAX_CALLS = 150  # finished calls kept with their text
MAX_TOOL_RUNS = 500
MAX_TEXT = 20_000  # characters kept of one message
MAX_PROMPT = 60_000  # characters kept of one call's messages together
MAX_QUESTION = 160


@dataclass(frozen=True)
class Turn:
    """The chat turn the current calls and tool runs belong to."""

    id: str
    thread: str
    question: str


#: Set by the chat service for the duration of a turn; its child tasks inherit it. ``None`` outside the chat (voice).
TURN: contextvars.ContextVar[Turn | None] = contextvars.ContextVar("LLM_TRACE_TURN", default=None)


def clip(text: str, limit: int = MAX_TEXT) -> str:
    return text if len(text) <= limit else f"{text[:limit]}\n[... {len(text) - limit:,} more characters]"


def _part(part: Any) -> str:
    """One content part as text; pictures, sound and video are named with their size, never kept."""
    if not isinstance(part, dict):
        return str(part)
    if part.get("type") == "text":
        return str(part.get("text", ""))
    kind = str(part.get("type", "file")).replace("_url", "").replace("input_", "")
    size = len(json.dumps(part, default=str)) * 3 // 4  # base64 to bytes
    return f"[{kind}, about {max(1, size // 1024):,} KB]"


def readable(messages: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
    """The request's messages as (role, text), shortened to what the trace may keep."""
    out: list[dict[str, str]] = []
    left = MAX_PROMPT
    for i, m in enumerate(messages):
        if left <= 0:
            out.append({"role": "note", "text": f"[{len(messages) - i} more messages not kept]"})
            break
        content = m.get("content")
        text = "\n".join(_part(p) for p in content) if isinstance(content, list) else str(content or "")
        for call in m.get("tool_calls") or []:
            fn = call.get("function") or {}
            text = f"{text}\n-> {fn.get('name', '')}({fn.get('arguments', '')})".strip()
        text = clip(text, min(MAX_TEXT, left))
        left -= len(text)
        out.append({"role": str(m.get("role", "")), "text": text})
    return out


@dataclass
class CallTrace:
    id: str
    role: str
    started_at: float  # epoch seconds
    clock: float  # time.monotonic() at the start
    messages: list[dict[str, str]]
    tools_offered: list[str]
    turn: Turn | None = None
    provider: str = ""
    model: str = ""
    status: str = "running"  # running | ok | error | cancelled
    ms: int = 0
    first_token_ms: int | None = None  # streamed replies only
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost: float | None = None  # US dollars, when the provider reports it
    finish_reason: str = ""
    reply: str = ""
    reasoning: str = ""
    tool_calls: list[dict[str, str]] = field(default_factory=list)
    error: str | None = None
    attempts: list[str] = field(default_factory=list)  # providers and models that failed before the answer

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.clock) * 1000) if self.status == "running" else self.ms

    def trying(self, provider: str, model: str) -> None:
        self.provider, self.model = provider, model

    def watch(self, on_text: Callable[[str], Awaitable[None]]) -> Callable[[str], Awaitable[None]]:
        """``on_text`` that also notes when the first text arrived."""

        async def sink(text: str) -> None:
            if text and self.first_token_ms is None:
                self.first_token_ms = int((time.monotonic() - self.clock) * 1000)
            await on_text(text)

        return sink

    def brief(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "at": self.started_at,
            "model": self.model,
            "provider": self.provider,
            "purpose": self.role,
            "status": self.status,
            "ms": self.elapsed_ms(),
            "first_token_ms": self.first_token_ms,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cost": self.cost,
            "error": self.error,
            "question": self.turn.question if self.turn else None,
            "turn": self.turn.id if self.turn else None,
        }

    def full(self) -> dict[str, Any]:
        return {
            **self.brief(),
            "messages": self.messages,
            "tools_offered": self.tools_offered,
            "reply": self.reply,
            "reasoning": self.reasoning,
            "tool_calls": self.tool_calls,
            "finish_reason": self.finish_reason,
            "attempts": list(self.attempts),
        }


@dataclass(frozen=True)
class ToolRun:
    tool: str
    agent: str
    at: float
    ms: int
    ok: bool
    turn: str | None = None


class LlmTracer:
    def __init__(self, max_calls: int = MAX_CALLS) -> None:
        self.started_at = time.time()
        self.running: dict[str, CallTrace] = {}
        self.finished: deque[CallTrace] = deque(maxlen=max_calls)  # oldest first
        self.tool_runs: deque[ToolRun] = deque(maxlen=MAX_TOOL_RUNS)
        self.calls = self.errors = self.tokens = 0  # since the app started, also past ``max_calls``
        self.cost: float | None = None
        self._ids = itertools.count(1)
        self._recent: deque[tuple[float, int]] = deque()  # (end, tokens) of the last minute

    def start(
        self, role: str, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]] | None
    ) -> CallTrace:
        call = CallTrace(
            id=f"c{next(self._ids)}",
            role=role,
            started_at=time.time(),
            clock=time.monotonic(),
            messages=readable(messages),
            tools_offered=[str((t.get("function") or {}).get("name", "")) for t in tools or []],
            turn=TURN.get(),
        )
        self.running[call.id] = call
        return call

    def answered(self, call: CallTrace, response: Any) -> None:
        """The call ended with ``response`` (an ``LLMResponse``)."""
        usage = response.usage or {}
        call.provider = response.provider or call.provider
        call.model = response.model or call.model
        call.prompt_tokens = int(usage.get("prompt_tokens") or 0)
        call.completion_tokens = int(usage.get("completion_tokens") or 0)
        call.total_tokens = int(usage.get("total_tokens") or 0)
        cost = usage.get("cost")
        if isinstance(cost, int | float):
            call.cost = float(cost)
            self.cost = (self.cost or 0.0) + call.cost
        call.finish_reason = response.finish_reason
        call.reply = clip(response.content)
        call.reasoning = clip(response.reasoning)
        call.tool_calls = [
            {"name": c.name, "arguments": clip(c.raw_arguments or json.dumps(c.arguments, default=str))}
            for c in response.tool_calls
        ]
        self._end(call, "ok")

    def failed(self, call: CallTrace, error: str) -> None:
        call.error = error[:2000]
        self.errors += 1
        self._end(call, "error")

    def cancelled(self, call: CallTrace) -> None:
        self._end(call, "cancelled")

    def _end(self, call: CallTrace, status: str) -> None:
        call.ms = call.elapsed_ms()
        call.status = status
        self.running.pop(call.id, None)
        self.finished.append(call)
        self.calls += 1
        self.tokens += call.total_tokens
        self._recent.append((time.monotonic(), call.total_tokens))

    def tool(self, tool: str, agent: str, ms: int, ok: bool) -> None:
        turn = TURN.get()
        self.tool_runs.append(ToolRun(tool, agent, time.time(), ms, ok, turn.id if turn else None))

    def find(self, call_id: str) -> CallTrace | None:
        return self.running.get(call_id) or next((c for c in self.finished if c.id == call_id), None)

    def live(self) -> dict[str, Any]:
        now = time.monotonic()
        while self._recent and now - self._recent[0][0] > 60:
            self._recent.popleft()
        return {
            "running": [c.brief() for c in self.running.values()],
            "calls_last_minute": len(self._recent),
            "tokens_last_minute": sum(t for _, t in self._recent),
            "started_at": self.started_at,
            "calls": self.calls,
            "errors": self.errors,
            "tokens": self.tokens,
            "cost": self.cost,
        }
