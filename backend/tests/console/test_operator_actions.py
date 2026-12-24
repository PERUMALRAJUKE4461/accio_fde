"""Operator write-backs: the agent's validation, the same outbox, idempotent, never after opt-out."""

from datetime import date

import httpx
from sqlalchemy import select

from app.models import BrandConfig, ShipmentEvent
from app.writeback.retry_job import run_outbox_retry
from tests.agent.rt_helpers import conv_row, events, messages
from tests.console.helpers import opened, ops_get, ops_post


def _url(cid):
    return f"/api/ops/conversations/{cid}/actions"


async def test_reattempt_on_sunday_is_rejected_with_valid_dates(app_client, runtime, tenant, tms_env):
    tms_env.clock.set_today_ist(date(2026, 12, 25))  # Friday
    cid = await opened(runtime, tenant, tms_env, 0)
    r = await ops_post(
        app_client, _url(cid), {"action": "reattempt", "payload": {"date": "2026-12-27", "slot": "evening"}}
    )
    assert r.status_code == 422
    assert r.json()["detail"]["valid_dates"] == ["2026-12-25", "2026-12-26", "2026-12-28"]
    assert tms_env.fake.committed_writes() == []


async def test_valid_reattempt_writes_once_and_resolves(app_client, runtime, tenant, tms_env, session_factory):
    cid = await opened(runtime, tenant, tms_env, 0)
    await ops_post(app_client, f"/api/ops/conversations/{cid}/takeover")
    body = {"action": "reattempt", "payload": {"date": "2026-12-22", "slot": "morning"}}
    r = await ops_post(app_client, _url(cid), body, operator="Asha")
    assert r.status_code == 200 and r.json()["ok"] is True
    awb = tms_env.fake.ndrs[0]["awb"]
    assert [(w["action"], w["payload"]["date"], w["payload"]["slot"]) for w in tms_env.fake.committed_writes(awb)] == [
        ("reattempt", "2026-12-22", "morning")
    ]
    row = await conv_row(runtime.sf, cid)
    assert row.state == "RESOLVED" and row.outcome_type == "reattempt" and row.resolved_at is not None
    async with session_factory() as s:
        ev = (
            await s.execute(
                select(ShipmentEvent).where(
                    ShipmentEvent.conversation_id == cid, ShipmentEvent.type == "operator_action"
                )
            )
        ).scalar_one()
    assert ev.actor == "operator" and ev.data["action"] == "reattempt" and ev.data["operator"] == "Asha"

    again = await ops_post(app_client, _url(cid), body)  # same intent → same Idempotency-Key
    assert again.json()["ok"] is True and len(tms_env.fake.committed_writes(awb)) == 1


async def test_address_with_unserviceable_pincode_is_rejected(app_client, runtime, tenant, tms_env):
    cid = await opened(runtime, tenant, tms_env, 2, reason="ADDRESS_ISSUE")
    payload = {"line1": "Flat 9, Lake View", "landmark": "City Mall", "pincode": "999999"}
    r = await ops_post(app_client, _url(cid), {"action": "address_update", "payload": payload})
    assert r.status_code == 422 and "serviceable" in r.json()["detail"]["message"]
    bad = await ops_post(
        app_client, _url(cid), {"action": "address_update", "payload": {**payload, "pincode": "41102"}}
    )
    assert bad.status_code == 422
    assert tms_env.fake.committed_writes() == []
    ok = await ops_post(
        app_client, _url(cid), {"action": "address_update", "payload": {**payload, "pincode": "560038"}}
    )
    assert ok.json()["ok"] is True
    w = tms_env.fake.committed_writes(tms_env.fake.ndrs[2]["awb"])[0]
    assert w["payload"]["pincode"] == "560038" and w["payload"]["city"] == tms_env.fake.ndrs[2]["address"]["city"]


async def test_action_not_allowed_for_brand_is_403(app_client, runtime, tenant, tms_env, session_factory):
    async with session_factory() as s, s.begin():
        s.add(
            BrandConfig(
                brand=tms_env.fake.ndrs[0]["brand"], allowed_actions=["reattempt", "rto", "opt_out"], languages=["en"]
            )
        )
    cid = await opened(runtime, tenant, tms_env, 0)
    r = await ops_post(app_client, _url(cid), {"action": "prepaid", "payload": {}})
    assert r.status_code == 403 and tms_env.fake.committed_writes() == []


async def test_no_actions_on_opted_out_conversation(app_client, runtime, tenant, tms_env):
    cid = await opened(runtime, tenant, tms_env, 0)
    tok = (await conv_row(runtime.sf, cid)).chat_token
    await app_client.post(f"/api/chat/{tok}/messages", json={"text": "STOP"})
    r = await ops_post(app_client, _url(cid), {"action": "rto", "payload": {"reason": "x"}})
    assert r.status_code == 409
    assert [w["action"] for w in tms_env.fake.committed_writes()] == ["opt-out"]


async def test_rto_closes_refused_and_close_by_ops(app_client, runtime, tenant, tms_env):
    a = await opened(runtime, tenant, tms_env, 0)
    r = await ops_post(app_client, _url(a), {"action": "rto", "payload": {"reason": "Customer refused on call"}})
    assert r.json()["ok"] and (await conv_row(runtime.sf, a)).state == "CLOSED_REFUSED"
    b = await opened(runtime, tenant, tms_env, 1)
    r = await ops_post(app_client, f"/api/ops/conversations/{b}/close", {"reason": "duplicate shipment"})
    row = await conv_row(runtime.sf, b)
    assert r.status_code == 200 and row.outcome_type == "closed_by_ops" and row.closed_at and row.state == "HUMAN"


# ---------------------------------------------------------------- late settlement (M6 follow-up)


def _break_tms(fake):
    """Every write commits but its response is lost, and the shipment can't be read to verify."""
    real_get = fake._handle_get
    fake.lose_response_rate = 1.0
    fake._handle_get = lambda req, path: (
        httpx.Response(500, json={"error": {"code": "INTERNAL"}})
        if path.startswith("/v1/shipments")
        else real_get(req, path)
    )
    return real_get


async def _customer_facing(sf, cid) -> int:
    return len([m for m in await messages(sf, cid) if m.direction == "out"])


async def test_operator_write_settling_late_resolves_without_messaging(app_client, runtime, tenant, tms_env):
    fake = tms_env.fake
    cid = await opened(runtime, tenant, tms_env, 0)
    await ops_post(app_client, f"/api/ops/conversations/{cid}/takeover")
    sent_before = await _customer_facing(runtime.sf, cid)

    real_get = _break_tms(fake)
    body = {"action": "reattempt", "payload": {"date": "2026-12-22", "slot": "morning"}}
    r = (await ops_post(app_client, _url(cid), body)).json()
    assert r["ok"] is False and r["settled"] is False  # pending: the retry job will finish it
    pending = await conv_row(runtime.sf, cid)
    assert pending.mode == "human" and pending.resolved_at is None

    fake.lose_response_rate, fake._handle_get = 0.0, real_get
    tms_env.clock.advance(31)
    await run_outbox_retry(runtime.sf, runtime.tms, clock=tms_env.clock)

    row = await conv_row(runtime.sf, cid)
    assert row.state == "RESOLVED" and row.resolved_at is not None and row.outcome_type == "reattempt"
    assert row.mode == "human"  # the operator still owns it
    assert fake.reattempt_count(fake.ndrs[0]["awb"]) == 1  # same Idempotency-Key: committed once
    assert await _customer_facing(runtime.sf, cid) == sent_before  # the operator decides what to say
    att = (await ops_get(app_client, "/api/ops/attention")).json()["items"]
    assert str(cid) not in [c["id"] for c in att]
    evs = await events(runtime.sf, cid)
    settled = [e for e in evs if e.type in ("tms_write_succeeded", "tms_write_verified")]
    assert settled and all(e.actor == "operator" for e in settled)


async def test_operator_write_abandoned_stays_human_with_write_failed(app_client, runtime, tenant, tms_env):
    fake = tms_env.fake
    cid = await opened(runtime, tenant, tms_env, 0)
    await ops_post(app_client, f"/api/ops/conversations/{cid}/takeover")
    sent_before = await _customer_facing(runtime.sf, cid)

    fake.fail_before_commit_rate = 1.0  # the TMS is down for good
    body = {"action": "reattempt", "payload": {"date": "2026-12-22", "slot": "morning"}}
    r = (await ops_post(app_client, _url(cid), body)).json()
    assert r["settled"] is False
    for _ in range(4):
        tms_env.clock.advance(3600)
        await run_outbox_retry(runtime.sf, runtime.tms, clock=tms_env.clock, max_attempts=2)

    row = await conv_row(runtime.sf, cid)
    assert row.state == "HUMAN" and row.mode == "human" and row.resolved_at is None
    assert await _customer_facing(runtime.sf, cid) == sent_before
    att = {c["id"]: c for c in (await ops_get(app_client, "/api/ops/attention")).json()["items"]}
    assert "write_failed" in att[str(cid)]["attention_reasons"]
    assert fake.committed_writes() == []


async def test_operator_action_tms_calls_are_counted(app_client, runtime, tenant, tms_env):
    cid = await opened(runtime, tenant, tms_env, 2, reason="ADDRESS_ISSUE")
    await ops_post(app_client, f"/api/ops/conversations/{cid}/takeover")
    before = (await conv_row(runtime.sf, cid)).tms_calls
    payload = {"line1": "Flat 9, Lake View", "landmark": "City Mall", "pincode": "560038"}
    r = await ops_post(app_client, _url(cid), {"action": "address_update", "payload": payload})
    assert r.json()["ok"] is True
    row = await conv_row(runtime.sf, cid)
    assert row.tms_calls == before + 2  # one pincode check + one write
    m = (await ops_get(app_client, "/api/ops/metrics?from=2020-01-01&to=2030-12-31")).json()
    assert m["tms"]["avg_tms_calls"] == float(row.tms_calls)  # the only finished conversation
