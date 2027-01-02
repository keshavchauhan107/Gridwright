"""One instance per event loop. No prompt, response or credential storage."""

import asyncio
import sqlite3
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import time

from .config import Pool


class Ledger:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None, timeout=0.5, check_same_thread=False)
        # A second process must never reconstruct pending rows while the first is serving.
        try:
            self.db.execute("PRAGMA locking_mode=EXCLUSIVE")
            self.db.execute("BEGIN EXCLUSIVE")
            self.db.execute("COMMIT")
        except sqlite3.Error:
            self.db.close()
            raise
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS calls(
          id INTEGER PRIMARY KEY, ts REAL, profile TEXT, route TEXT, pool TEXT,
          status TEXT DEFAULT 'pending', tokens INTEGER);
        CREATE INDEX IF NOT EXISTS pool_window ON calls(pool,ts);
        UPDATE calls SET status='interrupted' WHERE status='pending';
        """)
        if "reserved" not in {r["name"] for r in self.db.execute("PRAGMA table_info(calls)")}:
            self.db.execute("ALTER TABLE calls ADD COLUMN reserved INTEGER NOT NULL DEFAULT 0")
        self.active: Counter[str] = Counter()
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="relay-ledger")

    def close(self) -> None:
        self.worker.shutdown()
        self.db.close()

    async def admit(self, profile: str, route: str, pool: str, limits: Pool, reserved: int) -> int | None:
        # Serialize the check and insert on a dedicated thread. A canceled caller may
        # already own a reservation by the time SQLite finishes writing it.
        pending = asyncio.get_running_loop().run_in_executor(
            self.worker, self.reserve, profile, route, pool, limits, reserved
        )
        try:
            return await asyncio.shield(pending)
        except asyncio.CancelledError:
            row = await pending
            if row is not None:
                await self.release(row, pool, "interrupted", None)
            raise

    async def release(self, row: int, pool: str, status: str, tokens: int | None) -> None:
        await asyncio.shield(
            asyncio.get_running_loop().run_in_executor(self.worker, self.finish, row, pool, status, tokens)
        )

    async def report(self) -> list[dict[str, object]]:
        return await asyncio.get_running_loop().run_in_executor(self.worker, self.usage)

    def reserve(self, profile: str, route: str, pool: str, limits: Pool, reserved: int) -> int | None:
        if self.active[pool] >= limits.concurrency:
            return None
        now = time()
        daily, minute, day_tokens, minute_tokens = self.db.execute(
            """SELECT count(*), count(*) FILTER (WHERE ts > :cut),
                coalesce(sum(coalesce(tokens,reserved)),0),
                coalesce(sum(coalesce(tokens,reserved)) FILTER (WHERE ts > :cut),0)
               FROM calls WHERE pool=:pool AND ts > :day""",
            {"cut": now - 60, "pool": pool, "day": now - 86400},
        ).fetchone()
        if daily >= limits.rpd or minute >= limits.rpm:
            return None
        if limits.tpm is not None and minute_tokens + reserved > limits.tpm:
            return None
        if limits.tpd is not None and day_tokens + reserved > limits.tpd:
            return None
        row = self.db.execute(
            "INSERT INTO calls(ts,profile,route,pool,reserved) VALUES (?,?,?,?,?)",
            (now, profile, route, pool, reserved),
        )
        self.active[pool] += 1
        return row.lastrowid

    def finish(self, row: int, pool: str, status: str, tokens: int | None) -> None:
        self.active[pool] -= 1
        self.db.execute("UPDATE calls SET status=?,tokens=? WHERE id=?", (status, tokens, row))

    def usage(self) -> list[dict[str, object]]:
        return [
            dict(row)
            for row in self.db.execute(
                """
            SELECT profile,route,pool,status,count(*) AS attempts,sum(tokens) AS reported_tokens,
                   sum(coalesce(tokens,reserved)) AS accounted_tokens,
                   count(*) FILTER (WHERE tokens IS NULL) AS unreported_attempts
            FROM calls WHERE ts>? GROUP BY profile,route,pool,status
        """,
                (time() - 86400,),
            )
        ]
