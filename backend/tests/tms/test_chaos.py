"""Headline test: under 30% pre-commit failures AND 30% lost responses, a stable idempotency
key means the courier gets exactly ONE re-attempt, for every one of 100 random seeds.

Run with -s to see the summary line for the walkthrough.
"""

import asyncio
import uuid

from app.testing.clock import FakeClock
from app.testing.fake_tms import FakeTMS, synthetic_ndrs
from app.tms.errors import TMSUnavailable

from .conftest import build_client

SEEDS = range(100)
OUTER_ATTEMPTS = 10  # simulates Module 5's outbox re-driving a failed write
AWB = "DLVFAKE100000"


async def drive(seed: int, key_per_attempt) -> tuple[FakeTMS, str, int]:
    """Call schedule_reattempt until success or a NON-ambiguous error. Returns (fake, outcome, retries)."""
    clock = FakeClock()
    fake = FakeTMS(ndrs=synthetic_ndrs(1), clock=clock, seed=seed, fail_before_commit_rate=0.3, lose_response_rate=0.3)
    client = build_client(fake, clock)
    outcome = "exhausted"
    for attempt in range(OUTER_ATTEMPTS):
        try:
            await client.schedule_reattempt(
                AWB, date=clock.today_ist(), slot="evening", idempotency_key=key_per_attempt(attempt)
            )
            outcome = "success"
            break
        except TMSUnavailable as exc:
            outcome = "ambiguous" if exc.ambiguous else "unavailable"
            if not exc.ambiguous:
                break
    return fake, outcome, client.metrics.retries


async def test_stable_key_never_double_books():
    stable = "ndr-" + "a" * 40
    calls = retries = 0
    outcomes = {}
    for seed in SEEDS:
        fake, outcome, r = await drive(seed, lambda _: stable)
        assert fake.reattempt_count(AWB) == 1, f"seed {seed}: {fake.reattempt_count(AWB)} re-attempts"
        assert outcome in ("success", "ambiguous"), f"seed {seed}: {outcome}"
        calls += fake.calls_total
        retries += r
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
    print(
        f"\n[chaos] stable key: seeds={len(SEEDS)} http_calls={calls} client_retries={retries} "
        f"outcomes={outcomes} duplicates=0"
    )


async def test_negative_control_fresh_key_per_attempt_double_books():
    # This is the vendor bug Karan described in the kick-off: a retry with a NEW key after a
    # lost response books the courier twice. If this test ever stops finding duplicates,
    # the chaos test above has lost its teeth.
    dupes = 0
    for seed in SEEDS:
        fake, _, _ = await drive(seed, lambda _: f"probe-{uuid.uuid4()}")
        dupes += fake.reattempt_count(AWB) >= 2
    print(f"\n[chaos] negative control (new key per attempt): seeds={len(SEEDS)} awbs_double_booked={dupes}")
    assert dupes >= 1


async def test_concurrent_same_key_commits_once():
    clock = FakeClock()
    fake = FakeTMS(ndrs=synthetic_ndrs(1), clock=clock)
    client = build_client(fake, clock)
    results = await asyncio.gather(
        *(
            client.schedule_reattempt(AWB, date=clock.today_ist(), slot="morning", idempotency_key="conc")
            for _ in range(10)
        )
    )
    assert fake.reattempt_count(AWB) == 1
    assert all(r.raw == results[0].raw for r in results)
