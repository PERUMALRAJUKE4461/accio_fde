"""A grader (or a retrying client) may fire several starts for the SAME awb at once."""

import asyncio

from sqlalchemy import func, select

from app.models import Conversation, NdrEvent, Tenant
from tests.api.test_eval_golden_e2e import KEY, _ndr


async def test_ten_concurrent_starts_for_one_awb(app_client, tms_env, session_factory):
    tms_env.factory.limiters._kwargs["limit"] = 100_000
    row = _ndr(900, {"brand": "Plum", "reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en", "city": "Pune"})
    tms_env.fake._add_ndr(row)

    async def start():
        return await app_client.post("/api/eval/conversations", json={"awb": row["awb"], "tms_api_key": KEY})

    responses = await asyncio.gather(*(start() for _ in range(10)))

    assert [r.status_code for r in responses] == [200] * 10, [r.text for r in responses if r.status_code != 200]
    async with session_factory() as s:
        assert await s.scalar(select(func.count()).select_from(Tenant)) == 1  # one tenant for the key
        assert await s.scalar(select(func.count()).select_from(NdrEvent).where(NdrEvent.awb == row["awb"])) == 1
        open_convs = await s.scalar(
            select(func.count())
            .select_from(Conversation)
            .where(Conversation.awb == row["awb"], Conversation.closed_at.is_(None))
        )
    assert open_convs == 1
    assert tms_env.fake.committed_writes(row["awb"]) == []  # starting a conversation never writes
