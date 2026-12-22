"""Headline: 100 seeded runs against a TMS that fails 25% of requests before committing, loses
25% of responses AFTER committing, and a process that crashes after sending 10% of the time.

Invariants for every seed:
  (1) the TMS commits each (awb, action) at most once, at all times;
  (2) final local status ∈ {succeeded, verified} ⇔ the TMS has exactly one commit;
  (3) no row is left in_flight;
  (4) every terminal transition produced exactly one settlement callback.
"""

import random
from collections import Counter
from datetime import timedelta

from app.config import Settings
from app.testing.clock import FakeClock
from app.testing.fake_tms import FakeTMS, synthetic_ndrs
from app.tms.registry import TMSClientFactory
from app.writeback import executor
from app.writeback.executor import execute_write
from app.writeback.retry_job import run_outbox_retry
from app.writeback.types import TERMINAL, WriteStatus

from .conftest import ADDRESS, enqueue, load, make_conv

SEEDS = range(100)
FAKE_PATH = {"reattempt": "reattempt", "address_update": "address", "prepaid": "payment-mode", "rto": "rto"}
FAKE_PATH["opt_out"] = "opt-out"


class SimulatedCrash(Exception):
    pass


def _payload(action: str, rng: random.Random, clock: FakeClock) -> dict:
    if action == "reattempt":
        today = clock.today_ist()
        days = [today + timedelta(days=d) for d in range(4) if (today + timedelta(days=d)).weekday() != 6]
        return {"date": rng.choice(days).isoformat(), "slot": rng.choice(["morning", "afternoon", "evening"])}
    if action == "address_update":
        return {**ADDRESS, "line1": f"Flat {rng.randint(1, 999)}, Sector {rng.randint(1, 99)}"}
    if action == "rto":
        return {"reason": "customer_refused"}
    return {}


async def test_chaos_no_duplicates_no_inconsistencies(session_factory, tenant, monkeypatch, settled):
    clock = FakeClock()
    fake = FakeTMS(ndrs=synthetic_ndrs(len(SEEDS)), clock=clock, fail_before_commit_rate=0.25, lose_response_rate=0.25)
    factory = TMSClientFactory(
        Settings(tms_base_url="https://tms.test"), clock=clock, transport=fake.transport, rng=random.Random(7)
    )
    crash_rng = random.Random(1234)
    real_settle = executor._settle

    async def maybe_crash(*args, **kwargs):
        if crash_rng.random() < 0.1:
            raise SimulatedCrash  # the TMS call already happened; our bookkeeping never does
        return await real_settle(*args, **kwargs)

    monkeypatch.setattr(executor, "_settle", maybe_crash)
    stats = Counter()
    try:
        for seed in SEEDS:
            rng = random.Random(seed)
            action = rng.choice(list(FAKE_PATH))
            conv = await make_conv(session_factory, tenant, fake.ndrs[seed])
            w = await enqueue(session_factory, tenant, conv, action, _payload(action, rng, clock), clock)
            path = FAKE_PATH[action]

            def commits(awb=conv.awb, path=path) -> int:
                return len(fake.committed_writes(awb, path))

            try:
                await execute_write(session_factory, factory, w.id, budget_s=20, clock=clock)
            except SimulatedCrash:
                stats["crashes"] += 1
            assert commits() <= 1  # (1)

            deadline = clock.now_utc() + timedelta(hours=2)
            row = await load(session_factory, w.id)
            while WriteStatus(row.status) not in TERMINAL and clock.now_utc() < deadline:
                if row.status == "in_flight":
                    clock.advance(121)  # past the stale-claim threshold
                else:
                    clock.advance(max(1.0, (row.next_attempt_at - clock.now_utc()).total_seconds() + 1))
                await run_outbox_retry(session_factory, factory, clock=clock)
                stats["retry_ticks"] += 1
                assert commits() <= 1  # (1) at all times
                row = await load(session_factory, w.id)

            ok = row.status in ("succeeded", "verified")
            if ok != (commits() == 1):  # (2)
                stats["inconsistencies"] += 1
            if row.status == "in_flight":  # (3)
                stats["left_in_flight"] += 1
            callbacks = [o for wid, o in settled if wid == w.id]
            if len(callbacks) != (1 if WriteStatus(row.status) in TERMINAL else 0):  # (4)
                stats["callback_mismatch"] += 1
            stats[row.status] += 1
            stats["duplicates"] += commits() > 1
            clock.advance(10)  # spread seeds out so the 28/min limiter isn't the thing under test
    finally:
        await factory.aclose()

    sends = sum(1 for r in fake.requests if r.method == "POST")
    verifies = sum(1 for r in fake.requests if r.method == "GET")
    print(
        f"\nchaos: seeds={len(SEEDS)} sends={sends} verifies={verifies} retries={stats['retry_ticks']} "
        f"crashes={stats['crashes']} succeeded={stats['succeeded']} verified={stats['verified']} "
        f"failed={stats['failed']} abandoned={stats['abandoned']} pending={stats['pending']} "
        f"duplicates={stats['duplicates']} inconsistencies={stats['inconsistencies']}"
    )
    assert stats["duplicates"] == 0 and stats["inconsistencies"] == 0
    assert stats["left_in_flight"] == 0 and stats["callback_mismatch"] == 0
    assert stats["crashes"] > 0 and stats["verified"] > 0  # the chaos actually exercised both paths
