"""get_or_create_tenant under concurrency: the grader may start many conversations on one new key at once."""

import asyncio

from sqlalchemy import func, select

from app.models import Tenant, TenantKind
from app.tenants import get_or_create_tenant


async def test_concurrent_first_use_of_a_key_creates_exactly_one_tenant(session_factory):
    async def one():
        async with session_factory() as s:
            tenant, created = await get_or_create_tenant(s, name="eval-race", api_key="race-key", kind=TenantKind.EVAL)
            return tenant.id, created

    # 10-way, within the test engine's pool (12): more would queue on the pool, not race on the DB.
    results = await asyncio.gather(*(one() for _ in range(10)), return_exceptions=True)
    errors = [r for r in results if isinstance(r, BaseException)]
    assert not errors, errors  # before the fix: UniqueViolation on tenants_api_key_hash_key

    assert len({tid for tid, _ in results}) == 1
    assert sum(created for _, created in results) == 1
    async with session_factory() as s:
        assert await s.scalar(select(func.count()).select_from(Tenant).where(Tenant.name == "eval-race")) == 1
