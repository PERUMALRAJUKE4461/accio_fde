import httpx
from sqlalchemy import select

from app.models import Conversation, TmsWrite
from app.writeback.executor import BACKOFF_S
from app.writeback.retry_job import run_outbox_retry

from .conftest import REATTEMPT, enqueue, event_types, load, run, seconds_until


async def test_backoff_sequence_then_abandoned_and_handed_to_ops(session_factory, tenant, conv, tms_env, settled):
    # Connect errors: provably never reached the TMS → plain retries, no verification needed.
    tms_env.fake.scripted.extend(httpx.ConnectError("down") for _ in range(200))
    w = await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock)

    await run(session_factory, tms_env, w)
    gaps = []
    for _ in range(7):
        row = await load(session_factory, w.id)
        assert row.status == "pending"
        gaps.append(seconds_until(row.next_attempt_at, tms_env.clock))
        tms_env.clock.advance(gaps[-1])
        assert (await run_outbox_retry(session_factory, tms_env.factory, clock=tms_env.clock, max_attempts=8))[
            "ran"
        ] == 1

    assert gaps == list(BACKOFF_S) == [30, 60, 120, 300, 600, 1200, 1800]
    row = await load(session_factory, w.id)
    assert row.status == "abandoned" and row.attempts == 8 and not row.ambiguous
    async with session_factory() as s:
        assert (await s.get(Conversation, conv.id)).state == "HUMAN"
    assert (await event_types(session_factory, conv.awb))[-2:] == ["tms_write_failed", "handed_to_ops"]
    [(_, outcome)] = settled
    assert outcome.status == "abandoned" and not outcome.ok


async def test_rows_not_yet_due_are_not_picked(session_factory, tenant, conv, tms_env):
    tms_env.fake.scripted.extend(httpx.ConnectError("down") for _ in range(5))
    w = await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock)
    await run(session_factory, tms_env, w)  # fails → due in 30 s

    tms_env.clock.advance(29)
    assert (await run_outbox_retry(session_factory, tms_env.factory, clock=tms_env.clock))["ran"] == 0
    tms_env.clock.advance(2)
    assert (await run_outbox_retry(session_factory, tms_env.factory, clock=tms_env.clock))["ran"] == 1
    async with session_factory() as s:
        assert (await s.execute(select(TmsWrite.status))).scalar_one() == "succeeded"
