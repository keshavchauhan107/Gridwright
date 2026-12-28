"""Metrics of the LLM calls for the chat's ``/usage`` panel: history from the ``llm_call`` table, live figures and
recent calls from the tracer (``llm.trace``). Without a database the history is what the tracer still holds.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal, get_args

from gridwright.llm.trace import CallTrace, LlmTracer

Period = Literal["today", "7d", "30d", "all"]
PERIODS: tuple[Period, ...] = get_args(Period)
PERIOD_LABEL: dict[Period, str] = {
    "today": "today",
    "7d": "the last 7 days",
    "30d": "the last 30 days",
    "all": "all time",
}
MAX_ROWS = 50_000  # newest calls read for one period
RECENT_CALLS = 40
_WAIT = re.compile(r"\d+(?:\.\d+)? s\b")  # "skipped for 9 s more": the same failure as for 4 s
RECENT_ERRORS = 4  # different ones
MAX_DAY_BARS = 60  # "all time" longer than this is shown by week
CACHE_S = 15.0  # the panel asks every few seconds; a finished call refreshes at once


@dataclass(frozen=True)
class Call:
    """One finished call, from the table or the tracer."""

    at: dt.datetime
    model: str
    purpose: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    ms: int
    ok: bool
    error: str | None = None


#: The newest calls since a time (``None`` = all), at most ``limit``, newest first.
History = Callable[[dt.datetime | None, int], Awaitable[list[Call]]]


def percentile(values: list[int], share: float) -> int | None:
    """Nearest-rank percentile; None without values."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def figures(calls: Iterable[Call]) -> dict[str, Any]:
    """Counts, tokens and times of a group of calls. Times are of answered calls only."""
    calls = list(calls)
    times = [c.ms for c in calls if c.ok]
    errors = sum(not c.ok for c in calls)
    return {
        "calls": len(calls),
        "errors": errors,
        "error_pct": round(100 * errors / len(calls), 1) if calls else 0.0,
        "prompt_tokens": sum(c.prompt_tokens for c in calls),
        "completion_tokens": sum(c.completion_tokens for c in calls),
        "total_tokens": sum(c.total_tokens for c in calls),
        "avg_ms": round(sum(times) / len(times)) if times else None,
        "p50_ms": percentile(times, 0.5),
        "p95_ms": percentile(times, 0.95),
        "max_ms": max(times, default=None),
    }


def grouped(calls: list[Call], key: Callable[[Call], str], name: str) -> list[dict[str, Any]]:
    groups: dict[str, list[Call]] = defaultdict(list)
    for c in calls:
        groups[key(c)].append(c)
    rows = [{name: k, **figures(v), "last_at": max(c.at for c in v).timestamp()} for k, v in groups.items()]
    return sorted(rows, key=lambda r: -r["calls"])


def failures(calls: list[Call]) -> list[dict[str, Any]]:
    """The failures, latest first; equal ones of a model are one entry with their count (``calls``: newest first)."""
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for c in calls:
        if c.ok:
            continue
        error = (c.error or "").removeprefix("All LLM providers failed: ")
        entry = found.setdefault(
            (c.model, _WAIT.sub("", error)),
            {"at": c.at.timestamp(), "model": c.model, "error": error, "count": 0},
        )
        entry["count"] += 1
    return list(found.values())


def _midnight(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, dt.time.min).astimezone()  # the server's own time zone


def since(period: Period, now: dt.datetime) -> dt.datetime | None:
    days = {"today": 0, "7d": 6, "30d": 29}.get(period)
    return None if days is None else _midnight(now.astimezone().date() - dt.timedelta(days=days))


def series(calls: list[Call], period: Period, now: dt.datetime) -> dict[str, Any]:
    """The calls over time in equal steps, empty ones included: hours today, else days, weeks for a long history."""
    now = now.astimezone()
    starts: list[dt.datetime]
    if period == "today":
        step, first = "hour", _midnight(now.date())
        starts = [
            first + dt.timedelta(hours=h) for h in range(int((now - first).total_seconds() // 3600) + 1)
        ]
    else:
        begin = since(period, now) or min((c.at for c in calls), default=now).astimezone()
        day = begin.date()
        step, width = "day", 1
        if (now.date() - day).days >= MAX_DAY_BARS:
            step, width = "week", 7
            day -= dt.timedelta(days=day.weekday())
        starts = [_midnight(day + dt.timedelta(days=d)) for d in range(0, (now.date() - day).days + 1, width)]
    buckets: list[list[Call]] = [[] for _ in starts]
    edges = [s.timestamp() for s in starts]
    for c in calls:
        at = c.at.timestamp()
        index = next((i for i in range(len(edges) - 1, -1, -1) if edges[i] <= at), None)
        if index is not None:
            buckets[index].append(c)
    return {
        "step": step,
        "points": [
            {
                "at": edge,
                **{k: v for k, v in figures(b).items() if k in ("calls", "errors", "total_tokens", "p50_ms")},
            }
            for edge, b in zip(edges, buckets, strict=True)
        ],
    }


def from_trace(call: CallTrace) -> Call:
    return Call(
        at=dt.datetime.fromtimestamp(call.started_at, dt.UTC),
        model=call.model or call.role,
        purpose=call.role,
        prompt_tokens=call.prompt_tokens,
        completion_tokens=call.completion_tokens,
        total_tokens=call.total_tokens,
        ms=call.ms,
        ok=call.status == "ok",
        error=call.error,
    )


def _stored(call: Call) -> dict[str, Any]:
    """A call of the table in the shape of ``CallTrace.brief``; it has no id, as its text was not kept."""
    return {
        "id": None,
        "at": call.at.timestamp() - call.ms / 1000,  # the table notes the end
        "model": call.model,
        "provider": "",
        "purpose": call.purpose,
        "status": "ok" if call.ok else "error",
        "ms": call.ms,
        "first_token_ms": None,
        "prompt_tokens": call.prompt_tokens,
        "completion_tokens": call.completion_tokens,
        "total_tokens": call.total_tokens,
        "cost": None,
        "error": call.error,
        "question": None,
        "turn": None,
    }


class UsageService:
    def __init__(
        self,
        tracer: LlmTracer,
        history: History | None = None,
        keys: Callable[[], list[dict[str, Any]]] | None = None,
    ) -> None:
        self.tracer = tracer
        self.history = history
        self.keys = keys
        self._cache: dict[Period, tuple[float, int, list[Call]]] = {}

    async def _calls(self, period: Period, now: dt.datetime) -> list[Call]:
        start = since(period, now)
        if self.history is None:
            calls = [from_trace(c) for c in reversed(self.tracer.finished) if c.status != "cancelled"]
            return [c for c in calls if start is None or c.at >= start]
        cached = self._cache.get(period)
        if cached and cached[1] == self.tracer.calls and time.monotonic() - cached[0] < CACHE_S:
            return cached[2]
        seen = (
            self.tracer.calls
        )  # read before the query: a call that ends meanwhile refreshes the next answer
        calls = await self.history(start, MAX_ROWS)
        self._cache[period] = (time.monotonic(), seen, calls)
        return calls

    def _tools(self) -> list[dict[str, Any]]:
        groups: dict[str, list[tuple[int, bool]]] = defaultdict(list)
        for run in self.tracer.tool_runs:
            groups[run.tool].append((run.ms, run.ok))
        rows = [
            {
                "tool": tool,
                "calls": len(runs),
                "errors": sum(not ok for _, ok in runs),
                "p50_ms": percentile([ms for ms, _ in runs], 0.5),
                "max_ms": max(ms for ms, _ in runs),
            }
            for tool, runs in groups.items()
        ]
        return sorted(rows, key=lambda r: -int(r["calls"] or 0))

    async def report(self, period: Period = "7d", now: dt.datetime | None = None) -> dict[str, Any]:
        now = now or dt.datetime.now(dt.UTC)
        calls = await self._calls(period, now)
        start = since(period, now)
        begin = start.timestamp() if start else 0.0
        traced = [c.brief() for c in reversed(self.tracer.finished) if c.started_at >= begin]
        older = (
            [_stored(c) for c in calls if c.at.timestamp() < self.tracer.started_at]
            if self.history and len(traced) < RECENT_CALLS
            else []
        )
        return {
            "period": period,
            "source": "database" if self.history else "memory",
            "truncated": len(calls) >= MAX_ROWS,
            "now": now.timestamp(),
            "live": self.tracer.live(),
            "totals": figures(calls),
            "series": series(calls, period, now),
            "models": grouped(calls, lambda c: c.model, "model"),
            "purposes": grouped(calls, lambda c: c.purpose, "purpose"),
            "tools": self._tools(),
            "errors": failures(calls)[:RECENT_ERRORS],
            "calls": [*traced, *older][:RECENT_CALLS],
            "keys": self.keys() if self.keys else [],
        }


def duration(ms: int | None) -> str:
    if ms is None:
        return "-"
    return f"{ms} ms" if ms < 1000 else f"{ms / 1000:.1f} s"


def summary(report: dict[str, Any]) -> str:
    """The figures of a report in one sentence, for the answer's text."""
    label = PERIOD_LABEL[report["period"]]
    t = report["totals"]
    if not t["calls"]:
        return f"No AI calls in {label}." if label != "today" else "No AI calls today."
    failed = f"{t['errors']} failed ({t['error_pct']:g} %)" if t["errors"] else "none failed"
    return (
        f"AI usage, {label}: **{t['calls']:,} calls**, {t['total_tokens']:,} tokens, {failed}, "
        f"typical answer in {duration(t['p50_ms'])} (slowest 5 %: over {duration(t['p95_ms'])})."
    )
