import httpx
import pytest

from app.testing.fake_tms import FakeTMS, synthetic_ndrs
from app.tms.errors import TMSAuthError, TMSNotFound, TMSUnavailable
from app.tms.models import parse_ndr_page
from app.tms.retry import RetryPolicy

from .conftest import build_client


async def test_iter_ndrs_pages_until_next_page_none(client, fake):
    ids = [n.ndr_id async for n in client.iter_ndrs(per_page=50)]
    assert len(ids) == len(set(ids)) == 120
    assert fake.calls_by_path["GET /v1/ndr"] == 3


async def test_per_page_is_clamped_to_server_cap(client, fake):
    page = await client.list_ndr_page(per_page=200)
    assert len(page.items) == 50 and fake.requests[-1].url.params["per_page"] == "50"


async def test_iter_ndrs_dedupes_repeated_items(clock):
    fake = FakeTMS(ndrs=synthetic_ndrs(120), clock=clock, repeat_item_across_pages=True)
    ids = [n.ndr_id async for n in build_client(fake, clock).iter_ndrs()]
    assert len(ids) == len(set(ids)) == 120


async def test_pagination_drift_documents_why_we_poll_without_status_filter(clock):
    """Closing NDRs while paging status=open shifts later items onto earlier pages → skipped.
    Paging with no filter is stable. This is why the poller pages unfiltered + upserts idempotently."""

    async def crawl(status):
        fake = FakeTMS(ndrs=synthetic_ndrs(120), clock=clock)
        seen = []
        async for n in build_client(fake, clock).iter_ndrs(status=status):
            seen.append(n.ndr_id)
            fake.close_ndr(n.ndr_id)  # our agent resolves it while we're still paging
        return seen

    assert len(await crawl("open")) < 120
    assert len(await crawl(None)) == 120


async def test_retries_5xx_then_succeeds(client, fake):
    fake.scripted.extend([httpx.Response(500), httpx.Response(500)])
    page = await client.list_ndr_page()
    assert len(page.items) == 50
    assert client.metrics.retries == 2 and client.metrics.http_5xx == 2


async def test_persistent_5xx_raises_unavailable_not_ambiguous_for_reads(clock):
    fake = FakeTMS(ndrs=synthetic_ndrs(5), clock=clock, fail_before_commit_rate=1.0)
    client = build_client(fake, clock)
    with pytest.raises(TMSUnavailable) as ei:
        await client.get_shipment("DLVFAKE100000")
    assert ei.value.ambiguous is False
    assert fake.calls_total == RetryPolicy().max_attempts


async def test_429_waits_retry_after_and_penalizes(client, fake, clock):
    fake.scripted.append(httpx.Response(429, headers={"Retry-After": "7"}))
    start = clock.monotonic()
    ship = await client.get_shipment("DLVFAKE100000")
    assert ship.awb == "DLVFAKE100000"
    assert clock.monotonic() - start >= 7
    assert client.metrics.http_429 == 1 and client.metrics.retries == 0


async def test_404_and_401_not_retried(clock, fake):
    client = build_client(fake, clock)
    with pytest.raises(TMSNotFound):
        await client.get_shipment("NOPE")
    assert fake.calls_total == 1
    fake.valid_keys = {"someone-else"}
    with pytest.raises(TMSAuthError):
        await client.get_shipment("DLVFAKE100000")
    assert fake.calls_total == 2


async def test_total_budget_is_enforced(clock):
    fake = FakeTMS(ndrs=synthetic_ndrs(5), clock=clock, fail_before_commit_rate=1.0, latency_s=3.0)
    client = build_client(fake, clock, RetryPolicy(max_attempts=50, total_budget_s=10.0))
    start = clock.monotonic()
    with pytest.raises(TMSUnavailable) as ei:
        await client.get_shipment("DLVFAKE100000")
    assert clock.monotonic() - start <= 10.0
    assert ei.value.budget_exhausted


async def test_per_call_budget_override(clock):
    fake = FakeTMS(ndrs=synthetic_ndrs(5), clock=clock, fail_before_commit_rate=1.0, latency_s=3.0)
    client = build_client(fake, clock, RetryPolicy(max_attempts=50))
    start = clock.monotonic()
    with pytest.raises(TMSUnavailable):
        await client._request("GET", "/v1/shipments/DLVFAKE100000", budget_s=4.0)
    assert clock.monotonic() - start <= 4.0


async def test_pincode_cache_ttl(client, fake, clock):
    r1 = await client.check_pincode("400001")
    r2 = await client.check_pincode("400001")
    assert r1.serviceable and r2 == r1
    assert fake.calls_total == 1 and client.metrics.cache_hits == 1
    clock.advance(3601)
    await client.check_pincode("400001")
    assert fake.calls_total == 2
    r = await client.check_pincode("999999")
    assert r.serviceable is False and r.valid is True  # probe step_08 shape


async def test_pincode_format_checked_locally(client, fake):
    for bad in ("41102", "012345", "abcdef"):
        with pytest.raises(ValueError):
            await client.check_pincode(bad)
    assert fake.calls_total == 0


async def test_get_ndr_by_awb(client):
    assert (await client.get_ndr_by_awb("DLVFAKE100007")).ndr_id == "NDRFAKE00007"
    assert await client.get_ndr_by_awb("NOPE") is None


@pytest.mark.parametrize("wrapper", ["data", "items", "results", "ndrs", None])
def test_tolerant_page_parsing(wrapper):
    rows = synthetic_ndrs(2)
    body = rows if wrapper is None else {wrapper: rows, "page": 1, "next_page": None, "extra": "ok"}
    page = parse_ndr_page(body)
    assert [n.ndr_id for n in page.items] == ["NDRFAKE00000", "NDRFAKE00001"]
    assert page.next_page is None


def test_page_parsing_rejects_unknown_shape():
    with pytest.raises(ValueError):
        parse_ndr_page({"weird": 1})
