import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.models import ShipmentEvent
from app.timeline.events import get_timeline, record_event
from tests.conftest import PRIMARY_KEY

AWB = "DLVFAKE100000"


async def test_unknown_type_rejected(session_factory, tenant):
    async with session_factory() as s:
        with pytest.raises(ValueError):
            record_event(s, tenant_id=tenant.id, awb=AWB, type="made_up", actor="system")


async def test_data_is_masked(session_factory, tenant):
    async with session_factory() as s:
        record_event(
            s,
            tenant_id=tenant.id,
            awb=AWB,
            type="message_in",
            actor="customer",
            data={"text": "call me on 9876543210, pin 560038", "nested": ["+91 98765 43210"]},
        )
        await s.commit()
        ev = (await s.execute(select(ShipmentEvent))).scalar_one()
    assert ev.data == {"text": "call me on [PHONE], pin [PIN]", "nested": ["[PHONE]"]}


async def test_append_only_trigger(session_factory, tenant):
    async with session_factory() as s:
        record_event(s, tenant_id=tenant.id, awb=AWB, type="ndr_received", actor="system")
        await s.commit()
    for sql in ("UPDATE shipment_events SET type='closed'", "DELETE FROM shipment_events"):
        async with session_factory() as s:
            with pytest.raises(DBAPIError, match="append-only"):
                await s.execute(text(sql))


async def test_record_event_does_not_commit(session_factory, tenant):
    async with session_factory() as s:
        record_event(s, tenant_id=tenant.id, awb=AWB, type="ndr_received", actor="system")
        await s.rollback()
    async with session_factory() as s:
        assert (await s.execute(select(ShipmentEvent))).first() is None


async def test_timeline_merges_local_and_tms(session_factory, tenant, tms_env):
    client = tms_env.factory.get(PRIMARY_KEY)
    await client.schedule_reattempt(AWB, date=tms_env.clock.today_ist(), slot="evening", idempotency_key="k")
    async with session_factory() as s:
        record_event(s, tenant_id=tenant.id, awb=AWB, type="ndr_received", actor="system")
        await s.commit()
        tl = await get_timeline(s, client, tenant.id, AWB)
    assert tl["tms_timeline_available"] is True
    assert [e["type"] for e in tl["tms_timeline"]] == ["DELIVERY_FAILED", "REATTEMPT_SCHEDULED"]
    assert [e["type"] for e in tl["events"]] == ["ndr_received"]
    times = [e["at"] for e in tl["merged"]]
    assert times == sorted(times) and len(times) == 3


async def test_timeline_survives_tms_outage(session_factory, tenant, tms_env):
    tms_env.fake.fail_before_commit_rate = 1.0
    async with session_factory() as s:
        record_event(s, tenant_id=tenant.id, awb=AWB, type="ndr_received", actor="system")
        await s.commit()
        tl = await get_timeline(s, tms_env.factory.get(PRIMARY_KEY), tenant.id, AWB)
    assert tl["tms_timeline_available"] is False and len(tl["events"]) == 1
