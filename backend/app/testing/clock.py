"""FakeClock: one controllable clock for limiter, retry waits, client and FakeTMS together."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time, timedelta

from app.clock import IST, Clock

# Mon 21 Dec 2026, 10:00 IST: a weekday morning, so "today..today+3" contains no Sunday surprises
# unless a test sets one up on purpose.
DEFAULT_START = datetime(2026, 12, 21, 10, 0, tzinfo=IST)


class FakeClock(Clock):
    def __init__(self, start: datetime = DEFAULT_START, monotonic_start: float = 1000.0) -> None:
        self._utc = start.astimezone(UTC)
        self._mono = monotonic_start
        self.sleeps: list[float] = []

    def now_utc(self) -> datetime:
        return self._utc

    def monotonic(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        self._mono += seconds
        self._utc += timedelta(seconds=seconds)

    async def sleep(self, seconds: float) -> None:
        """Advance time instantly instead of waiting; yield once so other tasks can run."""
        seconds = max(seconds, 0.0)
        self.sleeps.append(seconds)
        self.advance(seconds)
        await asyncio.sleep(0)

    def set_today_ist(self, day: date, at: time = time(10, 0)) -> None:
        self._utc = datetime.combine(day, at, tzinfo=IST).astimezone(UTC)
