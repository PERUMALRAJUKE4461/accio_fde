"""Walkthrough gold: the process dies after the TMS committed but before we recorded it."""

import pytest
from sqlalchemy import update

from app.models import TmsWrite
from app.writeback import executor
from app.writeback.retry_job import run_outbox_retry

from .conftest import REATTEMPT, enqueue, event_types, load, posts, run


class SimulatedCrash(Exception):
    pass


async def _crash(*_a, **_k):
    raise SimulatedCrash


async def _crash_after_send(session_factory, tenant, conv, tms_env, monkeypatch) -> TmsWrite:
    w = await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock)
    monkeypatch.setattr(executor, "_settle", _crash)  # dies between the TMS commit and our UPDATE
    with pytest.raises(SimulatedCrash):
        await run(session_factory, tms_env, w)
    monkeypatch.undo()
    assert (await load(session_factory, w.id)).status == "in_flight"
    assert tms_env.fake.reattempt_count(conv.awb) == 1  # the courier IS booked
    return w


async def test_stale_in_flight_is_resent_with_the_same_key(session_factory, tenant, conv, tms_env, monkeypatch):
    w = await _crash_after_send(session_factory, tenant, conv, tms_env, monkeypatch)

    tms_env.clock.advance(60)  # 1 min: could still be a live worker → untouched
    assert (await run_outbox_retry(session_factory, tms_env.factory, clock=tms_env.clock))["swept"] == 0
    assert (await load(session_factory, w.id)).status == "in_flight"

    tms_env.clock.advance(120)  # 3 min total: the claim is stale → recovered and resent
    stats = await run_outbox_retry(session_factory, tms_env.factory, clock=tms_env.clock)
    assert stats["swept"] == 1 and stats["ran"] == 1
    assert (await load(session_factory, w.id)).status == "succeeded"
    assert len(posts(tms_env.fake)) == 2  # sent twice…
    assert tms_env.fake.reattempt_count(conv.awb) == 1  # …booked once: the TMS replayed the stored key
    assert "tms_write_requeued" in await event_types(session_factory, conv.awb)


async def test_negative_control_fresh_key_on_resend_double_books(session_factory, tenant, conv, tms_env, monkeypatch):
    """Why the key is stored in the outbox, not generated at send time: simulate the latter."""
    w = await _crash_after_send(session_factory, tenant, conv, tms_env, monkeypatch)
    async with session_factory() as s, s.begin():
        await s.execute(
            update(TmsWrite).where(TmsWrite.id == w.id).values(idempotency_key="ndr-fresh-key-at-send-time")
        )

    tms_env.clock.advance(180)
    await run_outbox_retry(session_factory, tms_env.factory, clock=tms_env.clock)
    commits = tms_env.fake.reattempt_count(conv.awb)
    print(f"\nnegative control (fresh key on resend): courier bookings = {commits}")
    assert commits == 2
