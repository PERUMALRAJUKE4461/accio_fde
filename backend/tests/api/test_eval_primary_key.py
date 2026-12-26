"""Eval ownership follows conversations.created_via, not the tenant kind.

A grader (or our smoke test in existing-NDR mode) may call the eval hooks with OUR primary key.
That key resolves to the PRIMARY tenant, which used to make every message 404.
"""

import uuid

from sqlalchemy import select

from app.agent.jobs import send_openings
from app.ingestion.service import ingest_ndr
from app.models import Conversation, ReceivedVia
from tests.conftest import PRIMARY_KEY, ndr_from


async def test_start_and_message_with_the_primary_key_end_to_end(app_client, tms_env, tenant):
    tms_env.factory.limiters._kwargs["limit"] = 100_000
    row = tms_env.fake.ndrs[0]
    row["reason_code"] = "CUSTOMER_NOT_REACHABLE"
    r = await app_client.post("/api/eval/conversations", json={"awb": row["awb"], "tms_api_key": PRIMARY_KEY})
    assert r.status_code == 200 and r.json()["messages"], r.text
    cid = r.json()["conversation_id"]
    r = await app_client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "tomorrow evening"})
    assert r.status_code == 200 and r.json()["messages"]
    r = await app_client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "yes"})
    assert r.status_code == 200
    assert [w["action"] for w in tms_env.fake.committed_writes(row["awb"])] == ["reattempt"]


async def test_non_eval_conversation_still_404s(app_client, tms_env, tenant, session_factory):
    row = tms_env.fake.ndrs[1]
    async with session_factory() as s:
        await ingest_ndr(s, tenant, ndr_from(row), ReceivedVia.POLL)
    async with session_factory() as s:
        conv = (await s.execute(select(Conversation).where(Conversation.awb == row["awb"]))).scalar_one()
    assert conv.created_via == "poll"
    r = await app_client.post(f"/api/eval/conversations/{conv.id}/messages", json={"text": "hi"})
    assert r.status_code == 404


async def test_openings_job_never_greets_eval_or_demo_conversations(runtime, tms_env, tenant, session_factory):
    ids = {}
    for i, via in enumerate((ReceivedVia.EVAL, ReceivedVia.DEMO, ReceivedVia.POLL)):
        row = tms_env.fake.ndrs[10 + i]
        async with session_factory() as s:
            await ingest_ndr(s, tenant, ndr_from(row), via)
        async with session_factory() as s:
            ids[via] = (await s.execute(select(Conversation.id).where(Conversation.awb == row["awb"]))).scalar_one()
    await send_openings(runtime)
    async with session_factory() as s:
        state = {v: (await s.get(Conversation, cid)).state for v, cid in ids.items()}
    assert state[ReceivedVia.EVAL] == "NEW" and state[ReceivedVia.DEMO] == "NEW"
    assert state[ReceivedVia.POLL] == "GREETED"  # the job still does its normal work


async def test_eval_start_records_created_via_eval(app_client, tms_env, tenant, session_factory):
    tms_env.factory.limiters._kwargs["limit"] = 100_000
    row = tms_env.fake.ndrs[2]
    r = await app_client.post("/api/eval/conversations", json={"awb": row["awb"], "tms_api_key": PRIMARY_KEY})
    async with session_factory() as s:
        conv = await s.get(Conversation, uuid.UUID(r.json()["conversation_id"]))
    assert conv.created_via == "eval"
