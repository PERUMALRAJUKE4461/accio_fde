"""Helpers for tests that drive the real shell (orchestrator) on Postgres + FakeTMS + FakeLLM."""

from __future__ import annotations

import copy
import uuid

from sqlalchemy import select

from app.agent.orchestrator import handle
from app.agent.types import CustomerMessage, Start
from app.ingestion.service import ingest_ndr
from app.models import Conversation, Message, ReceivedVia, ShipmentEvent
from tests.conftest import ndr_from


async def new_conv(
    rt, tenant, fake, i: int, *, reason="CUSTOMER_NOT_REACHABLE", lang="en", remark="", **over
) -> uuid.UUID:
    row = copy.deepcopy(fake.ndrs[i])
    row.update(reason_code=reason, courier_remark=remark, **over)
    row["customer"]["preferred_language"] = lang
    async with rt.sf() as s:
        await ingest_ndr(s, tenant, ndr_from(row), ReceivedVia.SEED)
    async with rt.sf() as s:
        return (await s.execute(select(Conversation.id).where(Conversation.awb == row["awb"]))).scalar_one()


async def start(rt, conv_id, source="eval") -> list[str]:
    return await handle(rt, conv_id, Start(), sync_budget_s=25, source=source)


async def say(rt, conv_id, text: str) -> list[str]:
    return await handle(rt, conv_id, CustomerMessage(text), sync_budget_s=25, source="eval")


async def events(sf, conv_id) -> list[ShipmentEvent]:
    async with sf() as s:
        q = select(ShipmentEvent).where(ShipmentEvent.conversation_id == conv_id).order_by(ShipmentEvent.created_at)
        return list((await s.execute(q)).scalars())


async def templates_sent(sf, conv_id) -> list[str]:
    return [e.data["template"] for e in await events(sf, conv_id) if e.type == "message_out"]


async def conv_row(sf, conv_id) -> Conversation:
    async with sf() as s:
        return await s.get(Conversation, conv_id)


async def messages(sf, conv_id) -> list[Message]:
    async with sf() as s:
        q = select(Message).where(Message.conversation_id == conv_id).order_by(Message.seq)
        return list((await s.execute(q)).scalars())
