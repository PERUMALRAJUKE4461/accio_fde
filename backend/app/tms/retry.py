"""Retry/backoff policy pieces. The loop itself lives in TMSClient._request (one readable place).

Rules: retry 5xx, timeouts and transport errors with full-jitter exponential backoff;
429 waits Retry-After (does not use an attempt, does use the time budget); other 4xx never retry.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

DEFAULT_RETRY_AFTER = 2.0
MIN_RETRY_AFTER = 0.5
MAX_RETRY_AFTER = 60.0


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5  # attempts that hit 5xx/network (429 waits are not counted)
    base_delay: float = 0.5
    max_delay: float = 8.0
    # Total wall time per logical call. The eval hook runs synchronously inside one HTTP
    # request, so a call must give up and raise TMSUnavailable rather than hang the grader.
    total_budget_s: float = 20.0


def full_jitter_backoff(attempt: int, base: float, cap: float, rng: random.Random) -> float:
    """uniform(0, min(cap, base * 2**attempt)).

    Full jitter (AWS architecture blog): when the TMS blips, every client retrying at exactly
    0.5 s, 1 s, 2 s… arrives in synchronized waves and knocks it over again. Randomising the
    whole interval spreads retries out while keeping the same expected growth.
    """
    return rng.uniform(0, min(cap, base * 2**attempt))


def parse_retry_after(header: str | None, now: datetime | None = None) -> float:
    """Seconds to wait from a Retry-After header (delta-seconds or HTTP-date), clamped to [0.5, 60].

    Clamp low so we never hammer with 0; clamp high so a weird header can't park us for hours
    (the time budget then decides whether waiting is worth it at all).
    """
    if header is None:
        return DEFAULT_RETRY_AFTER
    header = header.strip()
    try:
        seconds = float(header)
    except ValueError:
        try:
            when = parsedate_to_datetime(header)
        except (TypeError, ValueError, IndexError):
            return DEFAULT_RETRY_AFTER
        if when is None:
            return DEFAULT_RETRY_AFTER
        seconds = (when - (now or datetime.now(UTC))).total_seconds()
    return min(max(seconds, MIN_RETRY_AFTER), MAX_RETRY_AFTER)


def is_retryable_exception(exc: Exception) -> bool:
    return isinstance(exc, httpx.TimeoutException | httpx.TransportError)


def request_may_have_been_sent(exc: Exception) -> bool:
    """False only when the request provably never reached the server (couldn't connect / get a
    pool slot). Anything later (read timeout, dropped connection) leaves the outcome unknown."""
    return not isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout | httpx.PoolTimeout)
