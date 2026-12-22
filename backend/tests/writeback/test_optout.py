from sqlalchemy import select

from app.ingestion.service import IngestResult, ingest_ndr
from app.models import Conversation, CustomerOptout, NdrEvent, ReceivedVia
from app.writeback.optout import is_opted_out, record_optout
from app.writeback.outbox import enqueue_write
from tests.conftest import ndr_from

from .conftest import count, load, run


async def _stop(sf, tenant, conv_id, clock):
    """What the M4B shell will do on STOP: suppress locally + queue the TMS opt-out, one transaction."""
    async with sf() as s, s.begin():
        conv = await s.get(Conversation, conv_id)
        ndr = await s.get(NdrEvent, conv.ndr_event_id)
        newly = await record_optout(s, tenant=tenant, conversation=conv, ndr_event=ndr, clock=clock)
        write = await enqueue_write(s, tenant=tenant, conversation=conv, action="opt_out", payload={}, clock=clock)
    return newly, write, ndr.phone_hash


async def test_local_optout_holds_even_when_tms_is_down(session_factory, tenant, conv, tms_env):
    tms_env.fake.fail_before_commit_rate = 1.0  # TMS returns 500 for everything
    _, write, phone_hash = await _stop(session_factory, tenant, conv.id, tms_env.clock)
    await run(session_factory, tms_env, write)
    assert (await load(session_factory, write.id)).status == "pending"  # TMS opt-out still owed…
    async with session_factory() as s:  # …but locally the customer is already suppressed
        c = await s.get(Conversation, conv.id)
        assert c.opted_out and c.state == "OPTED_OUT" and c.closed_at is not None
        assert await is_opted_out(s, tenant.id, phone_hash)


async def test_new_ndr_for_opted_out_phone_is_suppressed(session_factory, tenant, conv, tms_env):
    await _stop(session_factory, tenant, conv.id, tms_env.clock)
    first, other = tms_env.fake.ndrs[0], tms_env.fake.ndrs[1]
    new_ndr = {**other, "customer": {**other["customer"], "phone": first["customer"]["phone"]}}
    async with session_factory() as s:
        assert await ingest_ndr(s, tenant, ndr_from(new_ndr), ReceivedVia.SEED) == IngestResult.SUPPRESSED_OPTED_OUT
    async with session_factory() as s:
        states = (await s.execute(select(Conversation.state).where(Conversation.awb == other["awb"]))).scalars().all()
    assert states == ["SUPPRESSED"]  # recorded, never NEW: nothing will ever message them


async def test_double_stop_one_optout_row(session_factory, tenant, conv, tms_env):
    newly1, w1, _ = await _stop(session_factory, tenant, conv.id, tms_env.clock)
    newly2, w2, _ = await _stop(session_factory, tenant, conv.id, tms_env.clock)
    assert (newly1, newly2) == (True, False) and w1.id == w2.id
    assert await count(session_factory, CustomerOptout) == 1


async def test_is_opted_out_false_for_unknown_or_missing_hash(session_factory, tenant):
    async with session_factory() as s:
        assert not await is_opted_out(s, tenant.id, "0" * 64)
        assert not await is_opted_out(s, tenant.id, None)
