import json
import logging
from datetime import date

import httpx
import pytest

from app.writeback.outbox import REATTEMPT_NOTE
from app.writeback.retry_job import run_outbox_retry
from app.writeback.types import WriteStatus
from tests.conftest import PRIMARY_KEY

from .conftest import ADDRESS, REATTEMPT, enqueue, event_types, load, posts, run, seconds_until


def _500() -> httpx.Response:
    return httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "Upstream timeout"}})


CASES = [
    ("reattempt", REATTEMPT, "reattempt", {**REATTEMPT, "note": REATTEMPT_NOTE}),
    ("address_update", ADDRESS, "address", ADDRESS),
    ("prepaid", {}, "payment-mode", {"mode": "prepaid"}),
    ("rto", {"reason": "customer_refused"}, "rto", {"reason": "customer_refused"}),
    ("opt_out", {}, "opt-out", {}),
]


@pytest.mark.parametrize(("action", "payload", "path", "body"), CASES, ids=[c[0] for c in CASES])
async def test_each_action_calls_its_endpoint_with_the_stored_key(
    session_factory, tenant, conv, tms_env, action, payload, path, body
):
    w = await enqueue(session_factory, tenant, conv, action, payload, tms_env.clock)
    outcome = await run(session_factory, tms_env, w)
    assert outcome.status == WriteStatus.SUCCEEDED and outcome.settled
    [req] = posts(tms_env.fake)
    assert req.url.path == f"/v1/shipments/{conv.awb}/{path}"
    assert req.headers["Idempotency-Key"] == w.idempotency_key
    assert json.loads(req.content) == body


async def test_happy_path(session_factory, tenant, conv, tms_env, settled):
    w = await enqueue(session_factory, tenant, conv, "address_update", ADDRESS, tms_env.clock)
    outcome = await run(session_factory, tms_env, w)
    row = await load(session_factory, w.id)
    assert row.status == "succeeded" and row.attempts == 1 and row.done_at is not None and row.claimed_at
    # The TMS echoes the address back; the stored response must not hold it in clear.
    assert row.response_json["address"]["line1"] == "[REDACTED]" and row.response_json["awb"] == conv.awb
    types = await event_types(session_factory, conv.awb)
    assert types[-3:] == ["tms_write_queued", "tms_write_attempt", "tms_write_succeeded"]
    assert settled == [(w.id, outcome)] and outcome.ok


async def test_lost_response_once_resend_is_deduped(session_factory, tenant, conv, tms_env, settled):
    tms_env.fake.lose_next = 1
    w = await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock)
    outcome = await run(session_factory, tms_env, w)
    assert outcome.status == WriteStatus.SUCCEEDED
    assert len(posts(tms_env.fake)) == 2 and tms_env.fake.reattempt_count(conv.awb) == 1
    assert len(settled) == 1


async def test_lost_response_every_time_is_verified_from_the_shipment(session_factory, tenant, conv, tms_env, settled):
    tms_env.fake.lose_response_rate = 1.0  # commits, then every response (and replay) is lost
    w = await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock)
    outcome = await run(session_factory, tms_env, w)
    assert outcome.status == WriteStatus.VERIFIED and outcome.settled and outcome.ok
    assert tms_env.fake.reattempt_count(conv.awb) == 1
    assert "tms_write_verified" in await event_types(session_factory, conv.awb)
    assert [o.status for _, o in settled] == [WriteStatus.VERIFIED]


async def test_500_before_commit_verify_absent_then_retry_job_succeeds(session_factory, tenant, conv, tms_env):
    tms_env.fake.scripted.extend(_500() for _ in range(5))  # every send of THIS call fails, nothing commits
    w = await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock)
    outcome = await run(session_factory, tms_env, w)
    row = await load(session_factory, w.id)
    # 5xx may have committed → ambiguous → verify (healthy GET) says absent → back to pending.
    assert outcome.status == WriteStatus.PENDING and not outcome.settled
    assert row.ambiguous and seconds_until(row.next_attempt_at, tms_env.clock) == 30
    assert tms_env.fake.reattempt_count(conv.awb) == 0

    tms_env.clock.advance(31)
    assert (await run_outbox_retry(session_factory, tms_env.factory, clock=tms_env.clock))["ran"] == 1
    row = await load(session_factory, w.id)
    assert row.status == "succeeded" and row.attempts == 2 and not row.ambiguous
    assert tms_env.fake.reattempt_count(conv.awb) == 1


async def test_tms_unreachable_for_verify_stays_pending_ambiguous(session_factory, tenant, conv, tms_env, settled):
    tms_env.fake.scripted.extend(httpx.ReadTimeout("gone") for _ in range(20))  # writes AND reads time out
    w = await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock)
    outcome = await run(session_factory, tms_env, w)
    row = await load(session_factory, w.id)
    assert row.status == "pending" and row.ambiguous and outcome.ambiguous_unresolved
    assert tms_env.fake.reattempt_count(conv.awb) == 0 and settled == []


async def test_422_fails_without_retry(session_factory, tenant, conv, tms_env, settled):
    w = await enqueue(session_factory, tenant, conv, "address_update", {**ADDRESS, "pincode": "999999"}, tms_env.clock)
    outcome = await run(session_factory, tms_env, w)
    assert outcome.status == WriteStatus.FAILED and "NOT_SERVICEABLE" in outcome.error
    assert len(posts(tms_env.fake)) == 1
    [(_, o)] = settled
    assert not o.ok and not o.ambiguous_unresolved


async def test_idempotency_conflict_is_a_bug(session_factory, tenant, conv, tms_env, caplog):
    w = await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock)
    # Someone used OUR key with a different slot first; the TMS silently keeps that one (probe 11b).
    client = tms_env.factory.get(PRIMARY_KEY)
    await client.schedule_reattempt(
        conv.awb, date=date(2026, 12, 22), slot="morning", idempotency_key=w.idempotency_key
    )
    with caplog.at_level(logging.ERROR, logger="app.writeback"):
        outcome = await run(session_factory, tms_env, w)
    assert outcome.status == WriteStatus.FAILED
    assert any("BUG" in r.getMessage() for r in caplog.records)


async def test_opt_out_on_already_opted_out_shipment_succeeds(session_factory, tenant, conv, tms_env):
    tms_env.fake.shipments[conv.awb]["opted_out"] = True  # e.g. opted out earlier via another key
    w = await enqueue(session_factory, tenant, conv, "opt_out", {}, tms_env.clock)
    assert (await run(session_factory, tms_env, w)).status == WriteStatus.SUCCEEDED  # probe: 200


async def test_opt_out_409_opted_out_is_business_idempotent(session_factory, tenant, conv, tms_env):
    tms_env.fake.scripted.append(httpx.Response(409, json={"error": {"code": "OPTED_OUT", "message": "x"}}))
    w = await enqueue(session_factory, tenant, conv, "opt_out", {}, tms_env.clock)
    assert (await run(session_factory, tms_env, w)).status == WriteStatus.SUCCEEDED


async def test_reattempt_409_opted_out_fails(session_factory, tenant, conv, tms_env):
    tms_env.fake.shipments[conv.awb]["opted_out"] = True
    w = await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock)
    outcome = await run(session_factory, tms_env, w)
    assert outcome.status == WriteStatus.FAILED and "OPTED_OUT" in outcome.error


async def test_budget_exhausted_returns_pending_not_in_flight(session_factory, tenant, conv, tms_env):
    tms_env.fake.latency_s = 30  # every request outlasts the client's read timeout
    w = await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock)
    start = tms_env.clock.monotonic()
    outcome = await run(session_factory, tms_env, w, budget_s=20)
    assert tms_env.clock.monotonic() - start <= 20.5  # fake seconds
    assert outcome.ambiguous_unresolved and not outcome.settled
    assert (await load(session_factory, w.id)).status == "pending"
