import asyncio

from app.testing.clock import FakeClock
from app.tms.ratelimit import LimiterRegistry, SlidingWindowLimiter


def make(clock: FakeClock, **kw) -> SlidingWindowLimiter:
    return SlidingWindowLimiter(monotonic=clock.monotonic, sleep=clock.sleep, **kw)


async def test_28_free_then_29th_waits_a_window():
    clock = FakeClock(monotonic_start=0.0)
    lim = make(clock)
    for _ in range(28):
        await lim.acquire()
    assert clock.monotonic() == 0.0 and clock.sleeps == []
    await lim.acquire()
    assert clock.monotonic() >= 60.0


async def test_rolling_window_property_under_concurrency():
    clock = FakeClock(monotonic_start=0.0)
    lim = make(clock)
    stamps: list[float] = []

    async def worker():
        for _ in range(10):
            await lim.acquire()
            stamps.append(clock.monotonic())

    await asyncio.gather(*(worker() for _ in range(20)))
    assert len(stamps) == 200
    stamps.sort()
    # For every window starting at a recorded timestamp, at most 28 admissions in [t, t+60).
    for i, t in enumerate(stamps):
        in_window = sum(1 for s in stamps[i:] if s < t + 60)
        assert in_window <= 28


async def test_background_reserve():
    clock = FakeClock(monotonic_start=0.0)
    lim = make(clock, limit=28, interactive_reserve=8)
    for _ in range(20):
        await lim.acquire("background")
    assert lim._wait_time(clock.monotonic(), "background") > 0  # 21st background must wait
    for _ in range(8):
        await lim.acquire("interactive")
    assert clock.monotonic() == 0.0  # interactive took the reserved 8 without waiting


async def test_penalize_blocks_all_priorities():
    clock = FakeClock(monotonic_start=0.0)
    lim = make(clock)
    lim.penalize(10)
    await lim.acquire("interactive")
    assert clock.monotonic() >= 10
    lim.penalize(10)
    start = clock.monotonic()
    await lim.acquire("background")
    assert clock.monotonic() >= start + 10


async def test_registry_independent_and_never_stores_raw_key():
    clock = FakeClock(monotonic_start=0.0)
    reg = LimiterRegistry(monotonic=clock.monotonic, sleep=clock.sleep)
    a, b = reg.get("key-one-SECRET"), reg.get("key-two-SECRET")
    assert a is reg.get("key-one-SECRET") and a is not b
    for _ in range(28):
        await a.acquire()
    await b.acquire()  # b's window is untouched
    assert clock.monotonic() == 0.0
    assert all("SECRET" not in k for k in reg._limiters)


async def test_acquire_gives_up_when_the_slot_frees_after_the_deadline():
    clock = FakeClock()
    lim = SlidingWindowLimiter(
        limit=2, window=60.0, interactive_reserve=0, monotonic=clock.monotonic, sleep=clock.sleep
    )
    assert await lim.acquire() and await lim.acquire()
    assert await lim.acquire(deadline=clock.monotonic() + 25) is False  # next slot in 60 s
    assert clock.sleeps == []  # failed fast, no waiting
    assert await lim.acquire(deadline=clock.monotonic() + 61) is True
