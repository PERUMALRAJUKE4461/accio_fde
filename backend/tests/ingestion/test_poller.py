import pytest
from sqlalchemy import func, select

from app.config import Settings
from app.ingestion.poller import poll_all_tenants, poll_tenant
from app.models import NdrEvent, Tenant, TenantKind
from app.tenants import get_or_create_tenant
from tests.conftest import PRIMARY_KEY

# The open-conversation cap has its own tests below; here it is lifted so these tests keep
# measuring paging, dedupe and the per-sweep cap.
S = Settings(poll_max_new_per_sweep=25, poll_max_open_conversations=100_000)


async def ndr_count(sf) -> int:
    async with sf() as s:
        return (await s.execute(select(func.count()).select_from(NdrEvent))).scalar_one()


async def test_capped_sweeps_eventually_ingest_everything(session_factory, tms_env, tenant):
    first = await poll_tenant(session_factory, tms_env.factory, tenant, settings=S)
    assert first.created == 25
    for _ in range(6):
        await poll_tenant(session_factory, tms_env.factory, tenant, settings=S)
    assert await ndr_count(session_factory) == 120  # unique constraint ⇒ no duplicate rows possible


async def test_unchanged_full_sweep_costs_only_pages(session_factory, tms_env, tenant):
    big = Settings(poll_max_new_per_sweep=1000, poll_max_open_conversations=100_000)
    await poll_tenant(session_factory, tms_env.factory, tenant, settings=big)
    before = tms_env.fake.calls_total
    stats = await poll_tenant(session_factory, tms_env.factory, tenant, settings=big)
    assert stats.created == 0 and stats.duplicates == 120
    assert tms_env.fake.calls_total - before == 3  # 120 NDRs / 50 per page


async def test_pilot_brand_allowlist(session_factory, tms_env, tenant):
    for i, n in enumerate(tms_env.fake.ndrs):
        n["brand"] = "Plum" if i % 2 else "boAt"
    stats = await poll_tenant(
        session_factory,
        tms_env.factory,
        tenant,
        settings=Settings(poll_max_new_per_sweep=1000, pilot_brands="Plum", poll_max_open_conversations=100_000),
    )
    assert stats.created == 60 and stats.skipped == 60
    async with session_factory() as s:
        assert set((await s.execute(select(NdrEvent.brand))).scalars()) == {"Plum"}


async def test_eval_tenant_is_never_polled(session_factory, tms_env, tenant):
    async with session_factory() as s:
        evalt, _ = await get_or_create_tenant(s, name="grader", api_key="grader-key", kind=TenantKind.EVAL)
    assert evalt.poll_enabled is False
    await poll_all_tenants(session_factory, tms_env.factory, S)
    assert tms_env.fake.calls_by_key["grader-key"] == 0
    assert tms_env.fake.calls_by_key[PRIMARY_KEY] > 0
    with pytest.raises(ValueError):
        await poll_tenant(session_factory, tms_env.factory, evalt, settings=S)


async def test_poller_uses_background_priority(session_factory, tms_env, tenant):
    limiter = tms_env.factory.get(PRIMARY_KEY).limiter
    seen = []
    orig = limiter.acquire

    async def spy(priority="interactive", **kw):
        seen.append(priority)
        return await orig(priority, **kw)

    limiter.acquire = spy
    await poll_tenant(session_factory, tms_env.factory, tenant, settings=S)
    assert seen and set(seen) == {"background"}


async def test_tms_failure_mid_sweep(session_factory, tms_env, tenant):
    def fail_after_first(page):
        if page == 1:
            tms_env.fake.fail_before_commit_rate = 1.0

    tms_env.fake.after_page = fail_after_first
    stats = await poll_tenant(session_factory, tms_env.factory, tenant, settings=Settings(poll_max_new_per_sweep=1000))
    assert stats.errors > 0 and stats.created == 50
    assert await ndr_count(session_factory) == 50
    async with session_factory() as s:
        t = await s.get(Tenant, tenant.id)
    assert t.last_poll_error and t.last_polled_at


async def test_drift_skipped_items_caught_next_sweep(session_factory, tms_env, tenant):
    """Closing NDRs mid-sweep shifts pages so sweep 1 skips some open NDRs; sweep 2 gets them."""
    fake = tms_env.fake

    def close_first_page(page):
        if page == 1:
            for n in fake.ndrs[:50]:
                n["status"] = "closed"

    fake.after_page = close_first_page
    big = Settings(poll_max_new_per_sweep=1000)
    s1 = await poll_tenant(session_factory, tms_env.factory, tenant, settings=big)
    assert s1.created < 120  # drift skipped some
    fake.after_page = None
    await poll_tenant(session_factory, tms_env.factory, tenant, settings=big)
    async with session_factory() as s:
        ids = set((await s.execute(select(NdrEvent.tms_ndr_id))).scalars())
    still_open = {n["ndr_id"] for n in fake.ndrs if n["status"] == "open"}
    assert still_open <= ids  # every open NDR is ingested after the second sweep


# ---------------------------------------------------------------- quota guards (2,010 open NDRs, as on the live key)

from app.testing.fake_tms import FakeTMS, synthetic_ndrs  # noqa: E402
from app.tms.registry import TMSClientFactory  # noqa: E402


@pytest.fixture
async def big_tms(tms_env):
    fake = FakeTMS(ndrs=synthetic_ndrs(2010), clock=tms_env.clock)
    factory = TMSClientFactory(Settings(tms_base_url="https://tms.test"), clock=tms_env.clock, transport=fake.transport)
    yield fake, factory
    await factory.aclose()


async def test_cap_hit_stops_paging_on_a_2010_ndr_key(session_factory, big_tms, tenant):
    fake, factory = big_tms
    st = Settings(poll_max_new_per_sweep=25, poll_max_open_conversations=100_000)
    stats = await poll_tenant(session_factory, factory, tenant, settings=st)
    assert stats.created == 25 and stats.pages == 1 and fake.calls_total == 1  # 25 new fit in page 1
    before = fake.calls_total
    stats = await poll_tenant(session_factory, factory, tenant, settings=st)
    # page 1 = 50 NDRs: 25 duplicates + the next 25 new → still one page
    assert stats.created == 25 and fake.calls_total - before == 1


async def test_open_conversation_cap_reads_one_page_and_ingests_nothing(session_factory, big_tms, tenant):
    fake, factory = big_tms
    await poll_tenant(session_factory, factory, tenant, settings=Settings(poll_max_new_per_sweep=60))
    before_rows, before_calls = await ndr_count(session_factory), fake.calls_total
    stats = await poll_tenant(session_factory, factory, tenant, settings=Settings(poll_max_open_conversations=60))
    assert stats.backlog_full and stats.created == 0 and stats.pages == 1
    assert fake.calls_total - before_calls == 1 and await ndr_count(session_factory) == before_rows


async def test_poll_max_pages_is_respected(session_factory, big_tms, tenant):
    fake, factory = big_tms
    st = Settings(poll_max_new_per_sweep=100_000, poll_max_open_conversations=100_000, poll_max_pages=3)
    stats = await poll_tenant(session_factory, factory, tenant, settings=st)
    assert stats.pages == 3 and fake.calls_total == 3 and stats.created == 150
