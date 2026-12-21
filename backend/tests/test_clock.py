from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from app import clock
from app.clock import IST, Clock, FrozenClock


def test_today_ist_differs_from_utc_date_at_0030_ist():
    # 00:30 IST on Wed 23 Dec 2026 == 19:00 UTC on Tue 22 Dec 2026.
    c = FrozenClock(datetime(2026, 12, 23, 0, 30, tzinfo=IST))
    assert c.now_utc().date() == date(2026, 12, 22)
    assert c.today_ist() == date(2026, 12, 23)
    assert c.today_ist() != c.now_utc().date()


def test_same_date_at_midday():
    c = FrozenClock(datetime(2026, 12, 23, 12, 0, tzinfo=IST))
    assert c.today_ist() == c.now_utc().date()


def test_frozen_clock_accepts_any_timezone_and_stores_utc():
    c = FrozenClock(datetime(2026, 12, 22, 19, 0, tzinfo=timezone(timedelta(hours=-5))))
    assert c.now_utc().tzinfo == UTC
    assert c.now_ist().utcoffset() == timedelta(hours=5, minutes=30)


def test_frozen_clock_rejects_naive_datetime():
    with pytest.raises(ValueError):
        FrozenClock(datetime(2026, 12, 23, 0, 30))


def test_advance_crosses_ist_midnight():
    c = FrozenClock(datetime(2026, 12, 26, 23, 50, tzinfo=IST))  # Saturday
    c.advance(minutes=20)
    assert c.today_ist() == date(2026, 12, 27)
    assert c.today_ist().weekday() == 6  # Sunday - matters for the no-Sunday rule later


def test_module_level_helpers_use_swappable_clock():
    frozen = FrozenClock(datetime(2026, 12, 23, 0, 30, tzinfo=IST))
    clock.set_clock(frozen)
    try:
        assert clock.today_ist() == date(2026, 12, 23)
        assert clock.now_utc() == frozen.now_utc()
        assert clock.get_clock() is frozen
    finally:
        clock.set_clock(Clock())


def test_real_clock_is_timezone_aware():
    assert Clock().now_utc().tzinfo is not None
    assert Clock().now_ist().utcoffset() == timedelta(hours=5, minutes=30)
