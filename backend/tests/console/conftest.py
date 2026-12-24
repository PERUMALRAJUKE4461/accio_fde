import pytest

from app.api import console


@pytest.fixture(autouse=True)
def _clear_tms_timeline_cache():
    # Process-wide cache keyed by AWB; FakeTMS reuses AWBs across tests.
    console._tms_timeline_cache.clear()
    yield
    console._tms_timeline_cache.clear()


@pytest.fixture(autouse=True)
async def _drop_test_brand_config(session_factory):
    # brand_configs is seed data (migration 0002), so the per-test TRUNCATE keeps it. Tests that
    # add a config for FakeTMS's "TestBrand" must not leak it into the next test.
    from sqlalchemy import delete

    from app.models import BrandConfig

    async def drop():
        async with session_factory() as s, s.begin():
            await s.execute(delete(BrandConfig).where(BrandConfig.brand == "TestBrand"))

    await drop()
    yield
    await drop()
