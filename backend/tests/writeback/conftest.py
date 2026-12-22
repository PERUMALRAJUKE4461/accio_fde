"""Write-back fixtures: real Postgres (TEST_DATABASE_URL) + FakeTMS + FakeClock.

Every test here depends on `session_factory`, so the whole folder skips without a test DB.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.ingestion.service import ingest_ndr
from app.models import Conversation, ReceivedVia, ShipmentEvent, TmsWrite
from app.writeback.executor import clear_settlement_handlers, execute_write, register_settlement_handler
from app.writeback.outbox import enqueue_write
from tests.conftest import ndr_from

TOMORROW = "2026-12-22"  # FakeClock starts Mon 21 Dec 2026, 10:00 IST
REATTEMPT = {"date": TOMORROW, "slot": "evening"}
ADDRESS = {"line1": "Flat 302, Sector 21", "landmark": "City Mall", "city": "Mumbai", "pincode": "400021"}


@pytest.fixture(autouse=True)
def _no_leftover_handlers():
    clear_settlement_handlers()
    yield
    clear_settlement_handlers()


@pytest.fixture
def settled() -> list:
    """Records every settlement callback as (write_id, outcome)."""
    calls: list = []

    async def handler(write, outcome) -> None:
        calls.append((write.id, outcome))

    register_settlement_handler(handler)
    return calls


async def make_conv(sf, tenant, row: dict) -> Conversation:
    async with sf() as s:
        await ingest_ndr(s, tenant, ndr_from(row), ReceivedVia.SEED)
    async with sf() as s:
        return (await s.execute(select(Conversation).where(Conversation.awb == row["awb"]))).scalar_one()


@pytest.fixture
async def conv(session_factory, tenant, tms_env) -> Conversation:
    return await make_conv(session_factory, tenant, tms_env.fake.ndrs[0])


async def enqueue(sf, tenant, conv, action: str, payload: dict, clock) -> TmsWrite:
    async with sf() as s, s.begin():
        return await enqueue_write(s, tenant=tenant, conversation=conv, action=action, payload=payload, clock=clock)


async def load(sf, write_id) -> TmsWrite:
    async with sf() as s:
        return await s.get(TmsWrite, write_id)


async def run(sf, env, write, budget_s: float = 20.0):
    return await execute_write(sf, env.factory, write.id, budget_s=budget_s, clock=env.clock)


async def event_types(sf, awb: str) -> list[str]:
    async with sf() as s:
        rows = await s.execute(
            select(ShipmentEvent.type).where(ShipmentEvent.awb == awb).order_by(ShipmentEvent.created_at)
        )
        return list(rows.scalars())


async def count(sf, model, *where) -> int:
    async with sf() as s:
        return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


def posts(fake, awb: str | None = None) -> list:
    return [r for r in fake.requests if r.method == "POST" and (awb is None or f"/{awb}/" in r.url.path)]


def seconds_until(when, clock) -> float:
    return (when - clock.now_utc()) / timedelta(seconds=1)
