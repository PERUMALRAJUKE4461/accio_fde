"""Tiny in-memory sliding-window rate limiter for the public endpoints (eval hooks, chat).

In-memory = per process. That's fine at our scale (one Railway instance); the TMS client has its
own per-key limiter. Real wall-clock time on purpose: this protects the live service.
"""

from __future__ import annotations

import time
from collections import deque

from fastapi import HTTPException


class KeyedRateLimiter:
    """At most `per_minute` hits per key in any `window_s` seconds (default: one minute; the demo
    entry uses an hour, so `per_minute` then means "per window")."""

    def __init__(self, per_minute: int, window_s: float = 60.0) -> None:
        self.per_minute = per_minute
        self.window_s = window_s
        self._hits: dict[str, deque[float]] = {}

    def check(self, key: str) -> None:
        now = time.monotonic()
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - self.window_s:
            hits.popleft()
        if len(hits) >= self.per_minute:
            retry = max(1, int(hits[0] + self.window_s - now))
            raise HTTPException(429, "rate limit exceeded, retry later", headers={"Retry-After": str(retry)})
        hits.append(now)
        if len(self._hits) > 10_000:  # bound memory: drop idle keys
            for k in [k for k, v in self._hits.items() if not v]:
                del self._hits[k]
