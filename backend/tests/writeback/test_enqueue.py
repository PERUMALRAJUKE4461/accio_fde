import json

import pytest
from sqlalchemy import text

from app.crypto import decrypt_str
from app.models import ShipmentEvent, TmsWrite
from app.writeback.outbox import REATTEMPT_NOTE, enqueue_write

from .conftest import ADDRESS, REATTEMPT, count, enqueue


async def test_same_intent_is_one_row_new_slot_is_a_new_key(session_factory, tenant, conv, tms_env):
    a = await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock)
    b = await enqueue(session_factory, tenant, conv, "reattempt", dict(REATTEMPT), tms_env.clock)
    assert a.id == b.id  # a duplicate "yes" / retried HTTP request: no second intent
    c = await enqueue(session_factory, tenant, conv, "reattempt", {**REATTEMPT, "slot": "morning"}, tms_env.clock)
    assert c.id != a.id and c.idempotency_key != a.idempotency_key
    assert await count(session_factory, TmsWrite) == 2


async def test_key_is_deterministic_no_time_in_payload(session_factory, tenant, conv, tms_env):
    a = await enqueue(session_factory, tenant, conv, "reattempt", REATTEMPT, tms_env.clock)
    tms_env.clock.advance(3600)
    # An extra caller field (a timestamp) is dropped by the payload whitelist, so the key can't drift.
    b = await enqueue(session_factory, tenant, conv, "reattempt", {**REATTEMPT, "requested_at": "now"}, tms_env.clock)
    assert a.idempotency_key == b.idempotency_key and a.id == b.id
    assert json.loads(decrypt_str(a.payload_enc)) == {**REATTEMPT, "note": REATTEMPT_NOTE}


async def test_rolled_back_caller_leaves_no_row(session_factory, tenant, conv, tms_env):
    async with session_factory() as s:
        await enqueue_write(
            s, tenant=tenant, conversation=conv, action="rto", payload={"reason": "x"}, clock=tms_env.clock
        )
        await s.rollback()
    assert await count(session_factory, TmsWrite) == 0
    assert await count(session_factory, ShipmentEvent, ShipmentEvent.type == "tms_write_queued") == 0


async def test_payload_masked_in_clear_and_complete_when_decrypted(session_factory, tenant, conv, tms_env):
    w = await enqueue(session_factory, tenant, conv, "address_update", ADDRESS, tms_env.clock)
    assert w.payload == {**ADDRESS, "line1": "[REDACTED]", "landmark": "[REDACTED]"}  # pincode/city kept
    assert json.loads(decrypt_str(w.payload_enc)) == ADDRESS
    async with session_factory() as s:
        clear = (await s.execute(text("SELECT (to_jsonb(t) - 'payload_enc')::text FROM tms_writes t"))).scalar()
        events = " ".join((await s.execute(text("SELECT data::text FROM shipment_events"))).scalars())
    for secret in ("Flat 302", "Sector 21", "City Mall"):
        assert secret not in clear and secret not in events


async def test_queued_event_recorded(session_factory, tenant, conv, tms_env):
    w = await enqueue(session_factory, tenant, conv, "prepaid", {}, tms_env.clock)
    async with session_factory() as s:
        ev = (await s.execute(text("SELECT data FROM shipment_events WHERE type='tms_write_queued'"))).scalar_one()
    assert ev == {"action": "prepaid", "write_id": str(w.id), "key_prefix": w.idempotency_key[:12]}


@pytest.mark.parametrize("pincode", ["40002", "4000210", "040021", ""])
async def test_invalid_pincode_never_enqueued(session_factory, tenant, conv, tms_env, pincode):
    with pytest.raises(ValueError):
        await enqueue(session_factory, tenant, conv, "address_update", {**ADDRESS, "pincode": pincode}, tms_env.clock)
    assert await count(session_factory, TmsWrite) == 0
