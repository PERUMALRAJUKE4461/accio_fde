"""20 eval conversations at once on ONE grader key, under the REAL limits: FakeTMS enforces
30 calls/min per key, our limiter allows 28 with 8 reserved for interactive calls.

Time is virtual. FakeClock.sleep advances time immediately, so 20 concurrent limiter waits
would add up (20 x 30 s). SimClock instead parks each sleeper until its wake time, and a driver
moves time to the earliest wake once tasks have had a moment of real time to run (their DB I/O
is real). Response times below are therefore fake seconds, comparable to EVAL_SYNC_BUDGET_S.
"""

import asyncio
import heapq
import statistics
import uuid

import pytest
from sqlalchemy import select

from app.config import Settings
from app.models import Conversation, ShipmentEvent
from app.testing.clock import FakeClock
from app.testing.fake_tms import FakeTMS
from app.tms.registry import TMSClientFactory
from app.writeback.retry_job import run_outbox_retry
from tests.agent.rt_helpers import templates_sent
from tests.api.test_eval_golden_e2e import KEY, _ndr
from tests.conftest import TmsEnv

AUTH = ("ops", "s3cret")


class SimClock(FakeClock):
    def __init__(self) -> None:
        super().__init__()
        self._sleepers: list[tuple[float, int, asyncio.Future]] = []
        self._seq = 0

    async def sleep(self, seconds: float) -> None:
        seconds = max(seconds, 0.0)
        self.sleeps.append(seconds)
        if seconds == 0:
            await asyncio.sleep(0)
            return
        fut = asyncio.get_running_loop().create_future()
        heapq.heappush(self._sleepers, (self._mono + seconds, self._seq, fut))
        self._seq += 1
        await fut

    async def drive(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            await asyncio.sleep(0.02)  # real time: let DB work in flight finish first
            if not self._sleepers:
                continue
            wake = self._sleepers[0][0]
            if wake > self._mono:
                self.advance(wake - self._mono)
            while self._sleepers and self._sleepers[0][0] <= self._mono:
                fut = heapq.heappop(self._sleepers)[2]
                if not fut.done():
                    fut.set_result(None)


@pytest.fixture
async def tms_env():  # overrides conftest's: real limits, virtual time
    clock = SimClock()
    fake = FakeTMS(clock=clock, rate_limit_per_min=30)
    factory = TMSClientFactory(Settings(tms_base_url="https://tms.test"), clock=clock, transport=fake.transport)
    yield TmsEnv(fake, factory, clock)
    await factory.aclose()


ADDRESS = "New address: Flat 9, Lake View Apartments, near City Mall, pincode 56003"
SCRIPTS = {  # kind: (reason, turns, TMS endpoint written, max TMS calls)
    "reattempt": ("CUSTOMER_NOT_REACHABLE", ["tomorrow evening", "yes"], "reattempt", 3),
    "address": ("ADDRESS_ISSUE", [ADDRESS, "Sorry, 560038", "yes"], "address", 4),
    "prepaid": ("COD_NOT_READY", ["cash nahi hai, UPI se de sakta hu?", "haan"], "payment-mode", 3),
    "rto": ("CUSTOMER_REFUSED", ["I never ordered this", "yes"], "rto", 3),
    "stop": ("CUSTOMER_NOT_REACHABLE", ["STOP"], "opt-out", 3),
}
MIX = ["reattempt"] * 6 + ["address"] * 4 + ["prepaid"] * 4 + ["rto"] * 3 + ["stop"] * 3


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))]


async def test_twenty_conversations_on_one_key(app_client, tms_env, session_factory, runtime, rt_settings):
    clock, fake = tms_env.clock, tms_env.fake
    times: list[float] = []
    status: list[int] = []

    async def post(url: str, body: dict) -> dict:
        t0 = clock.monotonic()
        r = await app_client.post(url, json=body)
        times.append(clock.monotonic() - t0)
        status.append(r.status_code)
        return r.json()

    async def converse(i: int, kind: str) -> tuple[str, str, uuid.UUID | None]:
        reason, turns, _, _ = SCRIPTS[kind]
        row = _ndr(i, {"brand": "Plum", "reason_code": reason, "language": "en", "city": "Pune"})
        fake._add_ndr(row)
        started = await post("/api/eval/conversations", {"awb": row["awb"], "tms_api_key": KEY})
        if "conversation_id" not in started:
            return kind, row["awb"], None
        cid = started["conversation_id"]
        for t in turns:
            await post(f"/api/eval/conversations/{cid}/messages", {"text": t})
        return kind, row["awb"], uuid.UUID(cid)

    stop = asyncio.Event()
    driver = asyncio.create_task(clock.drive(stop))
    try:
        runs = await asyncio.gather(*(converse(i, k) for i, k in enumerate(MIX)))
        pending_replies = sum(
            [(await templates_sent(session_factory, cid)).count("write_pending") for _, _, cid in runs if cid]
        )
        # Drain the outbox the way production does: the retry job, every minute.
        for _ in range(30):
            clock.advance(60)
            await run_outbox_retry(session_factory, tms_env.factory, clock=clock)
            if all(fake.committed_writes(awb) for _, awb, cid in runs if cid):
                break
    finally:
        stop.set()
        await driver

    # ---- report
    async with session_factory() as s:
        calls = {
            c.id: c.tms_calls for c in (await s.execute(select(Conversation))).scalars() if c.tms_calls is not None
        }
        totals = {
            e.conversation_id: e.data["calls"]
            for e in (await s.execute(select(ShipmentEvent).where(ShipmentEvent.type == "tms_calls_total"))).scalars()
        }
    print("\n20 conversations, one key, 30/min (fake seconds)")
    print(f"  eval requests: {len(times)}  status: { {c: status.count(c) for c in set(status)} }")
    print(f"  response time p50={statistics.median(times):.1f}s p95={pct(times, 0.95):.1f}s max={max(times):.1f}s")
    print(f"  budget EVAL_SYNC_BUDGET_S={rt_settings.eval_sync_budget_s}s; write_pending replies={pending_replies}")
    print("  kind       n  calls/conv (min/avg/max)  limit")
    for kind in SCRIPTS:
        cs = [calls[cid] for k, _, cid in runs if k == kind and cid]
        if cs:
            print(f"  {kind:<9} {len(cs):>2}  {min(cs)}/{sum(cs) / len(cs):.1f}/{max(cs)}{'':>15}<= {SCRIPTS[kind][3]}")
    metrics = (await app_client.get("/api/ops/metrics/tms", auth=AUTH)).json()
    print(f"  /api/ops/metrics/tms: {metrics}")

    # ---- assertions
    assert all(cid for _, _, cid in runs), f"some starts failed: {status}"
    for kind, awb, cid in runs:
        writes = fake.committed_writes(awb)
        assert [w["action"] for w in writes] == [SCRIPTS[kind][2]], (kind, awb, writes)  # exactly once
        assert calls[cid] <= SCRIPTS[kind][3], (kind, calls[cid])
        assert totals.get(cid) == calls[cid], (kind, totals.get(cid), calls[cid])
    assert metrics["conversations"] == 20
    # The customer always gets an answer within the budget; slow writes say "still confirming".
    assert pct(times, 0.95) <= rt_settings.eval_sync_budget_s
