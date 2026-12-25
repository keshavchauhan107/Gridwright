"""Budget guard for free OpenRouter models (docs/voice-agent.md section 10).

OpenRouter allows free models 20 requests a minute and 50 a day (1,000 a day once the account has bought $10),
per account, failed attempts included. The gateway counts the free requests it sends with each key and holds back
before OpenRouter refuses: a request waits briefly for a slot in the minute, or fails at once with
:class:`FreeAllowanceError`, which callers (the voice agent) can tell apart from other failures. When OpenRouter
itself answers that a free limit is used up, the key's allowance is marked used up too.

The counts live in memory: after a restart they start again from 0, and OpenRouter's own 429 is the backstop.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from typing import Any

from gridwright.core.errors import DependencyUnavailableError

ALLOWANCE_PREFIX = "free-model allowance"


class FreeAllowanceError(DependencyUnavailableError):
    """No free-model request may be sent now: the minute's or the day's allowance is used up."""


def _day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


class FreeAllowance:
    """The free requests sent with one key: a sliding one-minute window and a count per UTC day."""

    def __init__(self, rpm: int, rpd: int, clock: Callable[[], float] = time.time) -> None:
        self.rpm = max(0, rpm)
        self.rpd = max(0, rpd)
        self.clock = clock
        self.minute: deque[float] = deque()
        self.day = ""
        self.today = 0
        self.used_up_day: str | None = None  # OpenRouter said the day's limit is reached
        self.blocked_until = 0.0  # OpenRouter said the minute's limit is reached

    def _roll(self, now: float) -> None:
        day = _day(now)
        if day != self.day:
            self.day, self.today = day, 0
        while self.minute and now - self.minute[0] >= 60.0:
            self.minute.popleft()

    def used_up_today(self) -> bool:
        self._roll(self.clock())
        return self.used_up_day == self.day or (self.rpd > 0 and self.today >= self.rpd)

    def wait(self) -> float | None:
        """Seconds until the next free request may go (0 = now); None = not again today."""
        now = self.clock()
        if self.used_up_today():
            return None
        wait = max(0.0, self.blocked_until - now)
        if self.rpm and len(self.minute) >= self.rpm:
            wait = max(wait, 60.0 - (now - self.minute[0]))
        return wait

    def take(self) -> None:
        now = self.clock()
        self._roll(now)
        self.minute.append(now)
        self.today += 1

    def use_up_today(self) -> None:
        self._roll(self.clock())
        self.used_up_day = self.day

    def block_for(self, seconds: float) -> None:
        self.blocked_until = max(self.blocked_until, self.clock() + max(0.0, seconds))

    def explain(self, wait: float | None) -> str:
        """Why a request is held back (starts with ALLOWANCE_PREFIX, which the gateway matches)."""
        if wait is None:
            hours = (86400 - self.clock() % 86400) / 3600
            limit = f" ({self.rpd} requests)" if self.rpd and self.today >= self.rpd else ""
            return f"{ALLOWANCE_PREFIX} for today is used up{limit}; it resets at 00:00 UTC, in {hours:.1f} h"
        return (
            f"{ALLOWANCE_PREFIX} of {self.rpm} requests a minute is used up; the next slot is in {wait:.0f} s"
        )

    def stats(self) -> dict[str, Any]:
        self._roll(self.clock())
        return {
            "free_today": self.today,
            "free_last_minute": len(self.minute),
            "free_limit_day": self.rpd or None,
            "free_used_up": self.used_up_today(),
        }
