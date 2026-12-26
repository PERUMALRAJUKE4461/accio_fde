"""Scheduler jobs for the agent: send openings to NEW conversations, and reminders.

Both respect quiet hours (IST). Both rely on handle()'s per-conversation lock + core's
idempotency (a second Start or a stale ReminderDue produces nothing), so two workers picking the
same conversation can't double-message: the claim below only avoids wasted work.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import or_, select

from app.agent.orchestrator import Runtime, handle
from app.agent.types import ReminderDue, Start
from app.clock import in_quiet_hours
from app.models import BrandConfig, Conversation, ConvState, ReceivedVia, Tenant, TenantKind

log = logging.getLogger("app.agent.jobs")
JOB_BUDGET_S = 20.0


def _quiet(rt: Runtime) -> bool:
    return in_quiet_hours(rt.clock.now_utc(), rt.settings.quiet_hours_start, rt.settings.quiet_hours_end)


async def send_openings(rt: Runtime, *, batch: int = 20) -> int:
    if _quiet(rt):
        return 0
    async with rt.sf() as s, s.begin():
        ids = (
            (
                await s.execute(
                    select(Conversation.id)
                    .join(Tenant, Tenant.id == Conversation.tenant_id)
                    .where(
                        Conversation.state == ConvState.NEW.value,
                        Conversation.closed_at.is_(None),
                        # Eval and demo conversations are opened synchronously by their hook; a job
                        # racing it would steal the opening the caller is waiting for (and the demo
                        # opens in the visitor's chosen language).
                        Tenant.kind != TenantKind.EVAL.value,
                        Conversation.created_via.not_in((ReceivedVia.EVAL.value, ReceivedVia.DEMO.value)),
                    )
                    .order_by(Conversation.created_at)
                    .limit(batch)
                    .with_for_update(of=Conversation, skip_locked=True)
                )
            )
            .scalars()
            .all()
        )
    sent = 0
    for conv_id in ids:
        try:
            sent += bool(await handle(rt, conv_id, Start(), sync_budget_s=JOB_BUDGET_S, source="job"))
        except Exception:  # noqa: BLE001 - one bad conversation must not stop the batch
            log.exception("opening_failed", extra={"fields": {"conversation_id": str(conv_id)}})
    return sent


async def send_reminders(rt: Runtime, *, batch: int = 50) -> int:
    if _quiet(rt):
        return 0
    now = rt.clock.now_utc()
    async with rt.sf() as s:
        rows = (
            await s.execute(
                select(Conversation.id, Conversation.last_agent_msg_at, BrandConfig.reminder_minutes)
                .outerjoin(BrandConfig, BrandConfig.brand == Conversation.brand)
                .where(
                    Conversation.state.in_(
                        [ConvState.GREETED.value, ConvState.COLLECTING.value, ConvState.CONFIRMING.value]
                    ),
                    Conversation.mode == "agent",
                    Conversation.opted_out.is_(False),
                    Conversation.closed_at.is_(None),
                    Conversation.last_agent_msg_at.is_not(None),
                    # The AGENT spoke last (a question is waiting). Core caps it at one reminder
                    # per conversation; the next due hands to ops without messaging the customer.
                    or_(
                        Conversation.last_customer_msg_at.is_(None),
                        # <=: one handle() stamps the inbound and our answer with the same `now`.
                        Conversation.last_customer_msg_at <= Conversation.last_agent_msg_at,
                    ),
                )
                .order_by(Conversation.last_agent_msg_at)
                .limit(batch * 4)
            )
        ).all()
    sent = 0
    for conv_id, last_agent, minutes in rows:
        if last_agent > now - timedelta(minutes=minutes or rt.settings.reminder_after_minutes):
            continue
        if sent >= batch:
            break
        try:
            # core: 1st due → one reminder; 2nd due → hand to ops, no message (Ritu's rule).
            await handle(rt, conv_id, ReminderDue(), sync_budget_s=JOB_BUDGET_S, source="job")
            sent += 1
        except Exception:  # noqa: BLE001
            log.exception("reminder_failed", extra={"fields": {"conversation_id": str(conv_id)}})
    return sent
