import asyncio
import sqlite3
from collections import Counter

import pytest

from gridwright_relay.config import Pool, Profile
from gridwright_relay.ledger import Ledger
from gridwright_relay.scheduler import Scheduler


def profile(tier="interactive", wait=2000):
    return Profile(routes=["test"], priority=tier, queue_wait_ms=wait)


def test_weighted_fairness_and_fifo():
    async def scenario():
        scheduler = Scheduler(Pool(rpm=100, rpd=100, max_pending=24))
        order = []

        async def request(tier, index):
            async with scheduler.slot(profile(tier)) as admitted:
                assert admitted
                order.append((tier, index))

        async with scheduler.slot(profile()):
            tasks = [
                asyncio.create_task(request(t, i))
                for t in ("background", "interactive", "realtime")
                for i in range(8)
            ]
            await asyncio.sleep(0)
            assert scheduler.pending == 24
            async with scheduler.slot(profile()) as admitted:
                assert not admitted
        await asyncio.gather(*tasks)
        assert Counter(t for t, _ in order[:7]) == {"realtime": 4, "interactive": 2, "background": 1}
        for tier in ("background", "interactive", "realtime"):
            assert [i for t, i in order if t == tier] == list(range(8))
        assert scheduler.running == scheduler.pending == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("handoff", [False, True])
def test_cancel_during_wait_or_handoff(handoff):
    async def scenario():
        scheduler = Scheduler(Pool(rpm=3, rpd=4, max_pending=1))

        async def wait():
            async with scheduler.slot(profile()):
                pytest.fail("Canceled job ran")

        async with scheduler.slot(profile()):
            task = asyncio.create_task(wait())
            await asyncio.sleep(0)
            if not handoff:
                task.cancel()
        if handoff:
            task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert scheduler.running == scheduler.pending == 0
        async with scheduler.slot(profile()) as ok:
            assert ok

    asyncio.run(scenario())


def test_expiry_frees_queue_space():
    async def scenario():
        scheduler = Scheduler(Pool(rpm=3, rpd=4, max_pending=1))
        async with scheduler.slot(profile()):
            async with scheduler.slot(profile(wait=5)) as ok:
                assert not ok
            assert scheduler.pending == 0

    asyncio.run(scenario())


def test_parallel_token_reservations_and_reconciliation(tmp_path):
    async def scenario():
        ledger = Ledger(tmp_path / "calls.db")
        limits = Pool(rpm=10, rpd=20, concurrency=5, tpm=100)
        try:
            rows = await asyncio.gather(
                *(ledger.admit("chat", str(i), "shared", limits, 60) for i in range(5))
            )
            assert rows.count(None) == 4
            await ledger.release(next(i for i in rows if i is not None), "shared", "200", 20)
            other = await ledger.admit("summary", "other", "shared", limits, 80)
            assert other is not None
            await ledger.release(other, "shared", "interrupted", None)
            assert await ledger.admit("chat", "a", "shared", limits, 1) is None
            report = await ledger.report()
            assert sum(row["accounted_tokens"] for row in report) == 100
            assert sum(row["unreported_attempts"] for row in report) == 1
        finally:
            ledger.close()

    asyncio.run(scenario())


def test_restart_and_rolling_token_windows(tmp_path, monkeypatch):
    path = tmp_path / "calls.db"
    limits = Pool(rpm=50, rpd=100, tpm=100, tpd=150)
    now = 100000
    monkeypatch.setattr("gridwright_relay.ledger.time", lambda: now)
    ledger = Ledger(path)
    assert ledger.reserve("chat", "a", "shared", limits, 100)
    ledger.close()
    ledger = Ledger(path)
    try:
        assert ledger.usage()[0]["status"] == "interrupted"
        assert ledger.reserve("chat", "b", "shared", limits, 1) is None
        now += 60
        assert ledger.reserve("chat", "b", "shared", limits, 51) is None
        row = ledger.reserve("chat", "b", "shared", limits, 50)
        ledger.finish(row, "shared", "200", 50)
        now += 86340
        assert ledger.reserve("chat", "b", "shared", limits, 100)
    finally:
        ledger.close()


def test_existing_usage_migration(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE calls(id INTEGER PRIMARY KEY, ts REAL,profile TEXT,route TEXT,"
        "pool TEXT,status TEXT,tokens INTEGER)"
    )
    db.execute("INSERT INTO calls VALUES(1,unixepoch(),'chat','a','shared','200',45)")
    db.commit()
    db.close()
    ledger = Ledger(path)
    try:
        assert ledger.usage()[0]["accounted_tokens"] == 45
        assert ledger.reserve("chat", "a", "shared", Pool(rpm=3, rpd=10, tpd=50), 6) is None
    finally:
        ledger.close()
