"""Public "Try as a customer" entry: off by default, rate limited, capped, friendly when the TMS is down."""

import re

import httpx
import pytest

from app.api import demo
from app.api.deps import get_runtime
from app.config import Settings, get_settings
from app.db import get_session_factory
from app.main import create_app
from app.tms.registry import get_tms_factory
from tests.console.helpers import ops_get

BODY = {"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "ta"}


@pytest.fixture
async def demo_client(runtime, session_factory, tms_env, rt_settings, monkeypatch, tenant):
    monkeypatch.setattr(demo, "_limiter", None)
    rt_settings.enable_demo = True
    app = create_app(rt_settings)
    app.dependency_overrides[get_runtime] = lambda: runtime
    app.dependency_overrides[get_session_factory] = lambda: session_factory
    app.dependency_overrides[get_tms_factory] = lambda: tms_env.factory
    app.dependency_overrides[get_settings] = lambda: rt_settings
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as c:
        yield c


async def test_demo_route_absent_when_disabled():
    app = create_app(Settings(enable_demo=False))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as c:
        assert (await c.post("/api/demo/start", json=BODY)).status_code == 404


async def test_demo_creates_sandbox_ndr_and_opens_chat_in_language(demo_client, tms_env):
    before = len(tms_env.fake.ndrs)
    r = await demo_client.post("/api/demo/start", json=BODY)
    assert r.status_code == 200, r.text
    assert len(tms_env.fake.ndrs) == before + 1  # a NEW sandbox NDR, on our primary key
    chat = (await demo_client.get(f"/api/chat/{r.json()['chat_url'].split('/')[-1]}")).json()
    assert chat["language"] == "ta" and len(chat["messages"]) == 1
    assert re.search(r"[\u0B80-\u0BFF]", chat["messages"][0]["text"])  # Tamil script

    rows = (await ops_get(demo_client, "/api/ops/conversations")).json()["items"]
    mine = [x for x in rows if x["id"] == r.json()["conversation_id"]]
    assert mine and mine[0]["tenant_kind"] == "primary"


async def test_demo_rejects_unknown_reason(demo_client):
    assert (await demo_client.post("/api/demo/start", json={**BODY, "reason_code": "X"})).status_code == 422


async def test_per_ip_limit(demo_client, rt_settings):
    rt_settings.demo_per_ip_per_hour = 2
    codes = [(await demo_client.post("/api/demo/start", json=BODY)).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


async def test_daily_cap(demo_client, rt_settings):
    rt_settings.demo_max_per_day = 1
    assert (await demo_client.post("/api/demo/start", json=BODY)).status_code == 200
    r = await demo_client.post("/api/demo/start", json=BODY)
    assert r.status_code == 503 and "limit" in r.json()["detail"]


async def test_tms_down_is_a_friendly_503(demo_client, tms_env):
    tms_env.fake.fail_before_commit_rate = 1.0
    r = await demo_client.post("/api/demo/start", json=BODY)
    assert r.status_code == 503 and "try again" in r.json()["detail"].lower()
