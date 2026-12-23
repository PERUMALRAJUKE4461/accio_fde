"""Per-API-key sliding-window rate limiter with an interactive reserve.

Why a sliding window and NOT a token bucket with burst: the TMS allows 30 requests per
minute per key. A bucket of capacity B refilling at 30/min can admit 30 + B requests in
the first 60 s (the full bucket plus a minute of refill), which the server answers with 429s.
A deque of send timestamps lets us guarantee "at most `limit` in ANY rolling `window`", which
is exactly the server's contract (minus a small safety margin, see registry.py).
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Literal

from app.tms.idempotency import key_fingerprint

Priority = Literal["interactive", "background"]


class SlidingWindowLimiter:
    def __init__(
        self,
        limit: int = 28,
        window: float = 60.0,
        interactive_reserve: int = 8,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not 0 <= interactive_reserve < limit:
            raise ValueError("interactive_reserve must be in [0, limit)")
        self.limit = limit
        self.window = window
        self.interactive_reserve = interactive_reserve
        self._monotonic = monotonic
        self._sleep = sleep
        self._sent: deque[float] = deque()  # timestamps of admitted requests, oldest first
        self._blocked_until = 0.0
        self._lock = asyncio.Lock()

    def _cap(self, priority: Priority) -> int:
        # Background work (poller) may only fill the window up to limit - reserve, so the last
        # `reserve` slots are always available to a live customer conversation.
        return self.limit if priority == "interactive" else self.limit - self.interactive_reserve

    def _wait_time(self, now: float, priority: Priority) -> float:
        while self._sent and self._sent[0] <= now - self.window:
            self._sent.popleft()
        if self._blocked_until > now:
            return self._blocked_until - now
        cap = self._cap(priority)
        if len(self._sent) < cap:
            return 0.0
        # Need the window count to drop below cap: wait until that many oldest entries expire.
        return self._sent[len(self._sent) - cap] + self.window - now

    async def acquire(self, priority: Priority = "interactive", *, deadline: float | None = None) -> bool:
        """Wait until a request may be sent, then record it (True).

        deadline (monotonic): give up at once (False) if the slot would only free up after it,
        instead of sleeping up to a full window while a customer waits for a reply.
        """
        while True:
            # The lock makes check-and-record atomic; we sleep OUTSIDE it so others can proceed.
            async with self._lock:
                now = self._monotonic()
                wait = self._wait_time(now, priority)
                if wait <= 0:
                    self._sent.append(now)
                    return True
                if deadline is not None and now + wait > deadline:
                    return False
            await self._sleep(wait)

    def penalize(self, retry_after_seconds: float) -> None:
        """After a server 429: block ALL priorities until now + Retry-After."""
        self._blocked_until = max(self._blocked_until, self._monotonic() + retry_after_seconds)


class LimiterRegistry:
    """One limiter per API key (the limit is per key). Keyed by a hash: raw keys are never stored."""

    def __init__(self, **limiter_kwargs) -> None:
        self._kwargs = limiter_kwargs
        self._limiters: dict[str, SlidingWindowLimiter] = {}

    def get(self, api_key: str) -> SlidingWindowLimiter:
        fp = key_fingerprint(api_key, 16)
        if fp not in self._limiters:
            self._limiters[fp] = SlidingWindowLimiter(**self._kwargs)
        return self._limiters[fp]
