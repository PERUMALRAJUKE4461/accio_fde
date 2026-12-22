import asyncio

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from app.crypto import hash_phone
from app.ingestion.service import IngestResult, ingest_ndr
from app.models import BrandConfig, Conversation, CustomerOptout, NdrEvent, ReceivedVia, ShipmentEvent
from app.testing.fake_tms import synthetic_ndrs
from tests.conftest import ndr_from

ROW = synthetic_ndrs(1)[0] | {"status": "open"}


async def counts(sf):
    async with sf() as s:
        n = (await s.execute(select(func.count()).select_from(NdrEvent))).scalar_one()
        c = (await s.execute(select(func.count()).select_from(Conversation))).scalar_one()
    return n, c


async def event_types(sf):
    async with sf() as s:
        return [r for r in (await s.execute(select(ShipmentEvent.type).order_by(ShipmentEvent.created_at))).scalars()]


async def test_new_ndr_creates_row_conversation_events_and_no_plaintext_pii(session_factory, tenant):
    async with session_factory() as s:
        assert await ingest_ndr(s, tenant, ndr_from(ROW), ReceivedVia.POLL) == IngestResult.CREATED
    assert await counts(session_factory) == (1, 1)
    async with session_factory() as s:
        conv = (await s.execute(select(Conversation))).scalar_one()
        assert conv.state == "NEW" and len(conv.chat_token) >= 16
        for table in ("ndr_events", "conversations", "shipment_events"):
            dump = " ".join(r[0] for r in await s.execute(text(f"SELECT t::text FROM {table} t")))
            for secret in (ROW["customer"]["phone"], ROW["customer"]["name"], ROW["address"]["line1"]):
                assert secret not in dump, (table, secret)
    assert await event_types(session_factory) == ["ndr_received", "conversation_created"]


async def test_webhook_then_poll_is_duplicate(session_factory, tenant):
    async with session_factory() as s:
        await ingest_ndr(s, tenant, ndr_from(ROW), ReceivedVia.WEBHOOK)
    async with session_factory() as s:
        assert await ingest_ndr(s, tenant, ndr_from(ROW), ReceivedVia.POLL) == IngestResult.DUPLICATE
    assert await counts(session_factory) == (1, 1)


async def test_race_ten_concurrent_ingests(session_factory, tenant):
    async def one():
        async with session_factory() as s:  # separate session = separate connection
            return await ingest_ndr(s, tenant, ndr_from(ROW), ReceivedVia.POLL)

    results = await asyncio.gather(*(one() for _ in range(10)))
    assert sorted(results).count(IngestResult.CREATED) == 1
    assert results.count(IngestResult.DUPLICATE) == 9
    assert await counts(session_factory) == (1, 1)


async def test_opted_out_customer_is_suppressed(session_factory, tenant):
    async with session_factory() as s:
        s.add(CustomerOptout(tenant_id=tenant.id, phone_hash=hash_phone(ROW["customer"]["phone"]), awb="OLD"))
        await s.commit()
    async with session_factory() as s:
        assert await ingest_ndr(s, tenant, ndr_from(ROW), ReceivedVia.POLL) == IngestResult.SUPPRESSED_OPTED_OUT
    async with session_factory() as s:
        conv = (await s.execute(select(Conversation))).scalar_one()
    assert conv.state == "SUPPRESSED" and conv.closed_at is not None
    assert "conversation_suppressed" in await event_types(session_factory)


async def test_out_of_pilot_brand(session_factory, tenant):
    row = ROW | {"brand": "Plum"}
    async with session_factory() as s:
        await s.execute(update(BrandConfig).where(BrandConfig.brand == "Plum").values(in_pilot=False))
        await s.commit()
        assert await ingest_ndr(s, tenant, ndr_from(row), ReceivedVia.POLL) == IngestResult.OUT_OF_PILOT
    assert await counts(session_factory) == (1, 0)
    assert "out_of_pilot" in await event_types(session_factory)


async def test_closed_ndr_ignored(session_factory, tenant):
    async with session_factory() as s:
        assert await ingest_ndr(s, tenant, ndr_from(ROW | {"status": "closed"}), ReceivedVia.POLL) == (
            IngestResult.IGNORED_CLOSED
        )
    assert await counts(session_factory) == (1, 0)


async def test_partial_unique_index_one_open_conversation(session_factory, tenant):
    async with session_factory() as s:
        await ingest_ndr(s, tenant, ndr_from(ROW), ReceivedVia.POLL)
    async with session_factory() as s:
        first = (await s.execute(select(Conversation))).scalar_one()
        ndr_event_id, awb = first.ndr_event_id, first.awb  # read before the failed commit expires them
        s.add(Conversation(tenant_id=tenant.id, ndr_event_id=ndr_event_id, awb=awb, brand="x", reason_code="x"))
        with pytest.raises(IntegrityError):
            await s.commit()
    async with session_factory() as s:
        await s.execute(update(Conversation).values(closed_at=func.now()))
        s.add(Conversation(tenant_id=tenant.id, ndr_event_id=ndr_event_id, awb=awb, brand="x", reason_code="x"))
        await s.commit()  # allowed once the first is closed
