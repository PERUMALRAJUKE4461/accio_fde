import httpx
import pytest
from sqlalchemy import func, select

from app.config import Settings
from app.db import get_session_factory
from app.main import create_app
from app.models import NdrEvent
from app.testing.fake_tms import synthetic_ndrs
from app.tms.registry import get_tms_factory

ROW = synthetic_ndrs(1, seed=7)[0] | {"ndr_id": "NDRWEBHOOK1", "awb": "DLVWEB1"}


@pytest.fixture
async def http(session_factory, tms_env, tenant):
    app = create_app(Settings())
    app.dependency_overrides[get_session_factory] = lambda: session_factory
    app.dependency_overrides[get_tms_factory] = lambda: tms_env.factory
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as c:
        yield c


def url(tenant) -> str:
    return f"/api/webhooks/tms/{tenant.webhook_token}"


async def rows(sf) -> int:
    async with sf() as s:
        return (await s.execute(select(func.count()).select_from(NdrEvent))).scalar_one()


async def test_wrong_token(http):
    assert (await http.post("/api/webhooks/tms/nope", json={})).status_code == 401


async def test_full_payload_created_then_duplicate(http, tenant, session_factory):
    payload = {"event": "ndr.created", "data": ROW}
    r = await http.post(url(tenant), json=payload)
    assert r.status_code == 200 and r.json() == {"result": "created"}
    assert await rows(session_factory) == 1
    r = await http.post(url(tenant), json=payload)
    assert r.json() == {"result": "duplicate"} and await rows(session_factory) == 1
    for secret in (ROW["customer"]["phone"], ROW["customer"]["name"], ROW["address"]["line1"]):
        assert secret not in r.text


async def test_awb_only_fetches_from_tms(http, tenant, session_factory, tms_env):
    r = await http.post(url(tenant), json={"event": "ndr.created", "data": {"awb": "DLVFAKE100003"}})
    assert r.json() == {"result": "created"}
    assert tms_env.fake.calls_by_path["GET /v1/ndr"] == 1


async def test_awb_only_with_tms_down_is_deferred(http, tenant, session_factory, tms_env):
    tms_env.fake.fail_before_commit_rate = 1.0
    r = await http.post(url(tenant), json={"awb": "DLVFAKE100003"})
    assert r.status_code == 202 and r.json() == {"result": "deferred"}
    assert await rows(session_factory) == 0


async def test_garbage_and_other_events(http, tenant):
    assert (await http.post(url(tenant), content=b"{not json")).status_code == 400
    assert (await http.post(url(tenant), json=[1, 2])).status_code == 400
    r = await http.post(url(tenant), json={"event": "shipment.delivered", "data": {}})
    assert r.status_code == 200 and r.json()["result"] == "ignored"
