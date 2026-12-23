"""Tiny in-memory sliding-window rate limiter for the public endpoints (eval hooks, chat).

In-memory = per process. That's fine at our scale (one Railway instance); the TMS client has its
own per-key limiter. Real wall-clock time on purpose: this protects the live service.
"""

from __future__ import annotations

import time
from collections import deque

from fastapi import HTTPException


class KeyedRateLimiter:
    def __init__(self, per_minute: int) -> None:
        self.per_minute = per_minute
        self._hits: dict[str, deque[float]] = {}

    def check(self, key: str) -> None:
        now = time.monotonic()
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - 60:
            hits.popleft()
        if len(hits) >= self.per_minute:
            raise HTTPException(429, "rate limit exceeded, retry in a minute", headers={"Retry-After": "60"})
        hits.append(now)
        if len(self._hits) > 10_000:  # bound memory: drop idle keys
            for k in [k for k, v in self._hits.items() if not v]:
                del self._hits[k]
