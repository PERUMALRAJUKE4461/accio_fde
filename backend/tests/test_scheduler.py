import asyncio

from app.scheduler import Scheduler


async def test_failing_job_keeps_running(engine):
    calls = []

    async def job():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")

    s = Scheduler(engine)
    s.register("flaky", 0.01, job)
    await s.start()
    for _ in range(200):
        if len(calls) >= 3:
            break
        await asyncio.sleep(0.02)
    await s.stop()
    assert len(calls) >= 3
    assert s.jobs["flaky"].last_ok_at is not None


async def test_last_error_recorded(engine):
    async def job():
        raise RuntimeError("boom")

    s = Scheduler(engine)
    s.register("bad", 60, job)
    assert await s.run_once("bad") is True
    assert "boom" in s.jobs["bad"].last_error


async def test_advisory_lock_single_run_across_instances(engine):
    runs = []

    async def slow():
        runs.append(1)
        await asyncio.sleep(0.3)

    a, b = Scheduler(engine), Scheduler(engine)
    a.register("slow_job", 60, slow)
    b.register("slow_job", 60, slow)
    ran = await asyncio.gather(a.run_once("slow_job"), b.run_once("slow_job"))
    assert sorted(ran) == [False, True] and len(runs) == 1
    assert a.jobs["slow_job"].skipped_locked + b.jobs["slow_job"].skipped_locked == 1
    assert await a.run_once("slow_job") is True  # lock released afterwards


async def test_stop_is_fast_and_clean(engine):
    async def job():
        pass

    s = Scheduler(engine)
    s.register("idle", 10, job)
    await s.start()
    await asyncio.sleep(0.1)
    tasks = list(s._tasks)
    await asyncio.wait_for(s.stop(), timeout=1.0)
    assert all(t.done() for t in tasks)


async def test_tms_calls_per_job_include_nested_conversation_meters(engine):
    """A job's quota view counts every TMS request made inside it, even those inside a
    conversation's own metering() block (handle() opens one per conversation)."""
    from app.tms import meter

    async def job():
        meter.count_request()  # e.g. the poller's list call
        with meter.metering():  # e.g. handle() for one conversation
            meter.count_request()
            meter.count_request()

    s = Scheduler(engine)
    s.register("quota", 60, job)
    await s.run_once("quota")
    await s.run_once("quota")
    st = s.jobs["quota"].status()
    assert st["last_tms_calls"] == 3 and st["tms_calls_total"] == 6
    assert st["tms_calls_per_min"] == 0.6  # 6 calls over the 10-minute window
