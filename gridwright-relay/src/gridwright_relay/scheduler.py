"""Bounded, work-conserving scheduling on the Relay event loop."""

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from .config import Pool, Priority, Profile

# Under continuous contention the three classes receive 4:2:1 starts per cycle.
CYCLE: tuple[Priority, ...] = (
    "realtime",
    "interactive",
    "realtime",
    "background",
    "realtime",
    "interactive",
    "realtime",
)


class Scheduler:
    def __init__(self, pool: Pool):
        self.pool = pool
        self.running = 0
        self.cursor = 0
        self.waiters: dict[Priority, deque[asyncio.Future[None]]] = {tier: deque() for tier in CYCLE}

    @property
    def pending(self) -> int:
        return sum(map(len, self.waiters.values()))

    def _release(self) -> None:
        # Hand the slot directly to a waiting caller, so a new arrival cannot jump the queue.
        for _ in CYCLE:
            tier = CYCLE[self.cursor]
            self.cursor = (self.cursor + 1) % len(CYCLE)
            queue = self.waiters[tier]
            while queue:
                waiter = queue.popleft()
                if not waiter.done():
                    waiter.set_result(None)
                    return
        self.running -= 1

    async def _enter(self, profile: Profile) -> bool:
        if self.running < self.pool.concurrency:
            self.running += 1
            return True
        if not profile.queue_wait_ms or self.pending >= self.pool.max_pending:
            return False
        waiter = asyncio.get_running_loop().create_future()
        queue = self.waiters[profile.priority]
        queue.append(waiter)
        try:
            async with asyncio.timeout(profile.queue_wait_ms / 1000):
                await waiter
            return True
        except (TimeoutError, asyncio.CancelledError) as exc:
            if waiter.done() and not waiter.cancelled():
                # Cancellation raced with a direct handoff.
                self._release()
            elif waiter in queue:
                queue.remove(waiter)
            if isinstance(exc, TimeoutError):
                return False
            raise

    @asynccontextmanager
    async def slot(self, profile: Profile) -> AsyncIterator[bool]:
        admitted = await self._enter(profile)
        try:
            yield admitted
        finally:
            if admitted:
                self._release()

    def snapshot(self) -> dict[str, object]:
        return {
            "running": self.running,
            "concurrency": self.pool.concurrency,
            "max_pending": self.pool.max_pending,
            "waiting": {tier: len(queue) for tier, queue in self.waiters.items()},
        }
