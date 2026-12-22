"""Seed the demo: ensure a primary tenant, register its webhook, and ingest a capped set of NDRs.

Usage:
    python scripts/seed_demo.py [--api-key KEY] [--name NAME] [--max-new 25]

Idempotent by design: --max-new is the TARGET number of conversations for the primary tenant,
not "create N more". Re-running when the target is met creates nothing (no duplicate rows,
no extra LLM cost), which matches "run again → 0 new".
Key resolution: --api-key, else TMS_API_KEY env; if the DB already has a primary tenant it is reused.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO_ROOT / "backend")]

from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import get_sessionmaker  # noqa: E402
from app.ingestion.poller import poll_tenant  # noqa: E402
from app.models import Conversation, ConvState, Tenant, TenantKind  # noqa: E402
from app.tenants import get_or_create_tenant, tenant_api_key  # noqa: E402
from app.tms.client import TMSClient  # noqa: E402
from app.tms.errors import TMSError  # noqa: E402
from app.tms.registry import TMSClientFactory  # noqa: E402


async def seed(
    *,
    api_key: str | None,
    name: str,
    max_new: int,
    session_factory: async_sessionmaker[AsyncSession],
    factory: TMSClientFactory,
    app_base_url: str,
) -> dict:
    async with session_factory() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.is_primary))).scalar()
        if tenant is None:
            if not api_key:
                created = await TMSClient.create_sandbox_tenant(factory.http, factory.base_url, name)
                api_key = created["api_key"]
            tenant, _ = await get_or_create_tenant(session, name=name, api_key=api_key, kind=TenantKind.PRIMARY)
    print(f"[seed] primary tenant {tenant.id} (key ...{tenant_api_key(tenant)[-4:]})")

    public = app_base_url.startswith("https://")
    if public:
        url = f"{app_base_url.rstrip('/')}/api/webhooks/tms/{tenant.webhook_token}"
        try:
            await factory.get(tenant_api_key(tenant)).register_webhook(url)
            print("[seed] webhook registered")
        except TMSError as exc:
            print(f"[seed] webhook registration failed: {exc.code or exc.status}")
    else:
        print("[seed] APP_BASE_URL is not a public https URL: webhook not registered (poller only)")

    async def count() -> int:
        async with session_factory() as session:
            return (
                await session.execute(
                    select(func.count()).select_from(Conversation).where(Conversation.tenant_id == tenant.id)
                )
            ).scalar_one()

    existing = await count()
    to_create = max(0, max_new - existing)
    stats = None
    if to_create:
        stats = await poll_tenant(session_factory, factory, tenant, max_new=to_create)
    async with session_factory() as session:
        new_state = (
            await session.execute(
                select(func.count())
                .select_from(Conversation)
                .where(Conversation.tenant_id == tenant.id, Conversation.state == ConvState.NEW)
            )
        ).scalar_one()
    result = {
        "existing_before": existing,
        "created": stats.created if stats else 0,
        "conversations_total": await count(),
        "conversations_new": new_state,
    }
    print(f"[seed] {result}")
    return result


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    factory = TMSClientFactory(settings)
    try:
        await seed(
            api_key=args.api_key or os.getenv("TMS_API_KEY"),
            name=args.name,
            max_new=args.max_new,
            session_factory=get_sessionmaker(),
            factory=factory,
            app_base_url=settings.app_base_url,
        )
    finally:
        await factory.aclose()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Seed demo data (idempotent).")
    p.add_argument("--api-key")
    p.add_argument("--name", default="dellivery-primary")
    p.add_argument("--max-new", type=int, default=25, help="target number of conversations for the primary tenant")
    return asyncio.run(main_async(p.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
