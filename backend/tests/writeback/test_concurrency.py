import asyncio

from app.models import TmsWrite
from app.writeback.retry_job import run_outbox_retry

from .conftest import ADDRESS, REATTEMPT, enqueue, load, make_conv, posts, run


async def test_same_write_five_workers_one_send(session_factory, tenant, conv, tms_env, settled):
    w = await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock)
    await asyncio.gather(*(run(session_factory, tms_env, w) for _ in range(5)))
    assert len(posts(tms_env.fake)) == 1 and tms_env.fake.reattempt_count(conv.awb) == 1
    assert (await load(session_factory, w.id)).status == "succeeded"
    assert len(settled) == 1  # one terminal transition → one callback, however many callers


async def test_two_writes_same_awb_are_sequential_oldest_first(session_factory, tenant, conv, tms_env):
    tms_env.fake.latency_s = 1.0  # each HTTP call takes (fake) time, so overlap would be possible
    address = await enqueue(session_factory, tenant, conv, "address_update", ADDRESS, tms_env.clock)
    reattempt = await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock)
    # Start the NEWER one first: it must still wait for the address update.
    outcomes = await asyncio.gather(run(session_factory, tms_env, reattempt), run(session_factory, tms_env, address))
    assert all(o.ok for o in outcomes)
    assert [r.url.path.rsplit("/", 1)[1] for r in posts(tms_env.fake)] == ["address", "reattempt"]
    log = tms_env.fake.committed_writes(conv.awb)
    assert [c["action"] for c in log] == ["address", "reattempt"] and log[0]["at"] < log[1]["at"]


async def test_two_retry_workers_skip_locked_each_row_once(session_factory, tenant, tms_env):
    writes = []
    for row in tms_env.fake.ndrs[:20]:
        conv = await make_conv(session_factory, tenant, row)
        writes.append(await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock))
    stats = await asyncio.gather(
        run_outbox_retry(session_factory, tms_env.factory, clock=tms_env.clock),
        run_outbox_retry(session_factory, tms_env.factory, clock=tms_env.clock),
    )
    assert sum(s["ran"] for s in stats) == 20
    for w in writes:
        assert len(posts(tms_env.fake, w.awb)) == 1 and tms_env.fake.reattempt_count(w.awb) == 1
    async with session_factory() as s:
        assert {r.status for r in (await s.execute(TmsWrite.__table__.select())).all()} == {"succeeded"}
