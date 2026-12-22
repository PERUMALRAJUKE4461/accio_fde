"""Opt-out persistence: STOP means this customer is never messaged again, starting NOW.

WHY local suppression is committed first and independently of the TMS opt-out call: Legal's rule
is "never message again". If it depended on the TMS accepting /opt-out, an hour-long TMS outage
would be an hour in which reminders could still go out. So the customer_optouts row + the
conversation flag are committed in the caller's transaction (together with the outbox row for
the TMS opt-out), and the TMS call happens afterwards, retried by the outbox until it lands.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock, get_clock
from app.models import Actor, Conversation, ConvState, CustomerOptout, NdrEvent, Tenant
from app.timeline.events import record_event


async def record_optout(
    session: AsyncSession,
    *,
    tenant: Tenant,
    conversation: Conversation,
    ndr_event: NdrEvent,
    clock: Clock | None = None,
) -> bool:
    """Suppress the customer (by phone hash) and close the conversation. NEVER commits.

    Returns True if this call newly opted the conversation out (False for a repeated STOP).
    """
    now = (clock or get_clock()).now_utc()
    if ndr_event.phone_hash:
        # ON CONFLICT DO NOTHING: a double STOP (or two shipments' STOPs racing) → still one row.
        await session.execute(
            pg_insert(CustomerOptout)
            .values(tenant_id=tenant.id, phone_hash=ndr_event.phone_hash, awb=conversation.awb)
            .on_conflict_do_nothing(constraint="uq_customer_optouts_tenant_phone")
        )
    if conversation.opted_out:
        return False
    conversation.opted_out = True
    conversation.state = ConvState.OPTED_OUT
    conversation.closed_at = now
    record_event(
        session,
        tenant_id=tenant.id,
        awb=conversation.awb,
        conversation_id=conversation.id,
        type="opted_out",
        actor=Actor.CUSTOMER,
    )
    return True


async def is_opted_out(session: AsyncSession, tenant_id: uuid.UUID, phone_hash: str | None) -> bool:
    """Every outbound send path (M4B replies, reminders, operator messages) checks this first."""
    if not phone_hash:
        return False
    found = await session.execute(
        select(CustomerOptout.id).where(CustomerOptout.tenant_id == tenant_id, CustomerOptout.phone_hash == phone_hash)
    )
    return found.first() is not None
