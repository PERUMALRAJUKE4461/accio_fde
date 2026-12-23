"""LLM cost in ₹ and the daily budget.

The budget is the sum of messages.llm_cost_inr since IST midnight: no extra table, and the same
numbers the cost report (Module 7) reads. Over budget → the LLM is skipped (rules-only path).
"""

from __future__ import annotations

from datetime import datetime, time
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import IST, Clock
from app.config import Settings
from app.models import Message


def cost_inr(tokens_in: int, tokens_out: int, settings: Settings) -> Decimal:
    usd = (
        tokens_in * settings.llm_price_in_usd_per_mtok + tokens_out * settings.llm_price_out_usd_per_mtok
    ) / 1_000_000
    return Decimal(str(usd * settings.usd_inr)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


async def spent_today_inr(session: AsyncSession, clock: Clock) -> Decimal:
    midnight_ist = datetime.combine(clock.today_ist(), time(0), tzinfo=IST)
    total = await session.execute(
        select(func.coalesce(func.sum(Message.llm_cost_inr), 0)).where(Message.created_at >= midnight_ist)
    )
    return Decimal(total.scalar_one())


async def within_daily_budget(session: AsyncSession, settings: Settings, clock: Clock) -> bool:
    return await spent_today_inr(session, clock) < Decimal(str(settings.llm_daily_budget_inr))
