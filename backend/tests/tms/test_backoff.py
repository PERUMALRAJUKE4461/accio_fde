import random
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import pytest

from app.tms.retry import full_jitter_backoff, parse_retry_after


@pytest.mark.parametrize("attempt", range(11))
def test_full_jitter_within_bounds(attempt):
    rng = random.Random(attempt)
    upper = min(8.0, 0.5 * 2**attempt)
    draws = [full_jitter_backoff(attempt, 0.5, 8.0, rng) for _ in range(1000)]
    assert all(0 <= d <= upper <= 8.0 for d in draws)


def test_full_jitter_deterministic_with_seed():
    a = [full_jitter_backoff(3, 0.5, 8.0, random.Random(42)) for _ in range(3)]
    b = [full_jitter_backoff(3, 0.5, 8.0, random.Random(42)) for _ in range(3)]
    assert a == b


def test_parse_retry_after_variants():
    now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
    assert parse_retry_after("3") == 3.0
    assert parse_retry_after(format_datetime(now + timedelta(seconds=5), usegmt=True), now=now) == pytest.approx(
        5, abs=1
    )
    assert parse_retry_after("garbage") == 2.0
    assert parse_retry_after(None) == 2.0
    assert parse_retry_after("0") == 0.5
    assert parse_retry_after("999") == 60.0
