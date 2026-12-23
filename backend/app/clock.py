"""Injectable clock: the ONLY place the app asks "what time is it?".

Why: business rules (re-attempt window today..today+3, no Sundays) are defined in IST,
while servers run in UTC. At 00:30 IST it is still "yesterday" in UTC, so every
business-date decision must go through today_ist(). Tests freeze time with FrozenClock.
"""

import asyncio
import time
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


class Clock:
    """Real wall clock. Subclasses only need to override now_utc()."""

    def now_utc(self) -> datetime:
        return datetime.now(UTC)

    def now_ist(self) -> datetime:
        return self.now_utc().astimezone(IST)

    def today_ist(self) -> date:
        return self.now_ist().date()

    # Monotonic time + sleep live on the clock too, so rate limiting / retry waits can be
    # driven by a fake clock in tests (no real sleeping, fully deterministic).
    def monotonic(self) -> float:
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class FrozenClock(Clock):
    """A clock stuck at a fixed instant, for tests. Accepts any tz-aware datetime."""

    def __init__(self, at: datetime) -> None:
        if at.tzinfo is None:
            # A naive datetime is ambiguous (UTC? IST?) - exactly the bug we're guarding against.
            raise ValueError("FrozenClock needs a timezone-aware datetime")
        self._at = at.astimezone(UTC)

    def now_utc(self) -> datetime:
        return self._at

    def advance(self, **kwargs: float) -> None:
        self._at += timedelta(**kwargs)


_clock: Clock = Clock()


def get_clock() -> Clock:
    """FastAPI dependency; override with app.dependency_overrides[get_clock] in tests."""
    return _clock


def set_clock(clock: Clock) -> None:
    """Swap the process-wide clock (for non-request code such as the scheduler, in tests)."""
    global _clock
    _clock = clock


# Convenience functions for code outside request handlers.
def now_utc() -> datetime:
    return _clock.now_utc()


def now_ist() -> datetime:
    return _clock.now_ist()


def today_ist() -> date:
    return _clock.today_ist()


def in_quiet_hours(at: datetime, start_hour: int = 21, end_hour: int = 8) -> bool:
    """True if `at` (any tz-aware time) falls in [start, end) in IST; the window may cross midnight.

    21:00 is quiet, 08:00 is not: [21:00, 08:00). Applies to background openings and reminders
    only; a customer who writes to us at 23:00 still gets an answer.
    """
    t = at.astimezone(IST).time()
    start, end = dtime(start_hour), dtime(end_hour)
    if start <= end:
        return start <= t < end
    return t >= start or t < end
