"""Shared wiring: FakeClock + FakeTMS + a real TMSClient talking to it through MockTransport."""

import random

import httpx
import pytest

from app.testing.clock import FakeClock
from app.testing.fake_tms import FakeTMS, synthetic_ndrs
from app.tms.client import TMSClient
from app.tms.ratelimit import SlidingWindowLimiter
from app.tms.retry import RetryPolicy

KEY = "test_key_abc123"
BASE = "https://tms.test"


def build_client(fake: FakeTMS, clock: FakeClock, policy: RetryPolicy | None = None, key: str = KEY) -> TMSClient:
    http = httpx.AsyncClient(transport=fake.transport)
    limiter = SlidingWindowLimiter(28, 60.0, 8, monotonic=clock.monotonic, sleep=clock.sleep)
    return TMSClient(key, BASE, http, limiter, policy=policy, clock=clock, rng=random.Random(0))


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def fake(clock) -> FakeTMS:
    return FakeTMS(ndrs=synthetic_ndrs(120), clock=clock)


@pytest.fixture
def client(fake, clock) -> TMSClient:
    return build_client(fake, clock)
