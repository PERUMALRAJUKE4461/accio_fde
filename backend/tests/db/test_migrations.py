import asyncio

from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import alembic_config

TABLES = {
    "tenants",
    "brand_configs",
    "ndr_events",
    "conversations",
    "messages",
    "tms_writes",
    "shipment_events",
    "customer_optouts",
}


async def _inspect(url: str) -> dict:
    eng = create_async_engine(url, poolclass=NullPool)
    async with eng.connect() as c:
        tables = {r[0] for r in await c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'"))}
        idx = (
            await c.execute(text("SELECT indexdef FROM pg_indexes WHERE indexname='uq_conversations_open_per_ndr'"))
        ).scalar()
        trig = (
            await c.execute(text("SELECT count(*) FROM pg_trigger WHERE tgname='shipment_events_no_update_delete'"))
        ).scalar()
        brands = (
            (await c.execute(text("SELECT count(*) FROM brand_configs"))).scalar() if "brand_configs" in tables else 0
        )
    await eng.dispose()
    return {"tables": tables, "idx": idx, "trigger": trig, "brands": brands}


def test_upgrade_downgrade_upgrade(migrated_db):
    cfg = alembic_config()
    command.downgrade(cfg, "base")
    gone = asyncio.run(_inspect(migrated_db))
    assert not (TABLES & gone["tables"]) and gone["trigger"] == 0
    command.upgrade(cfg, "head")
    state = asyncio.run(_inspect(migrated_db))
    assert TABLES <= state["tables"]
    assert "UNIQUE" in state["idx"] and "closed_at IS NULL" in state["idx"]
    assert state["trigger"] == 1
    assert state["brands"] == 10
