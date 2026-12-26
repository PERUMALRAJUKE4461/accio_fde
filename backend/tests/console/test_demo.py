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


# ---------------------------------------------------------------- fallback when sandbox creation is down


@pytest.fixture
def sandbox_down(monkeypatch):
    from app.tms.client import TMSClient
    from app.tms.errors import TMSUnavailable

    async def boom(self, *a, **kw):
        raise TMSUnavailable("sandbox create 500")

    monkeypatch.setattr(TMSClient, "create_sandbox_ndr", boom)


async def _demo_event(session_factory, conversation_id):
    import uuid

    from sqlalchemy import select

    from app.models import ShipmentEvent

    async with session_factory() as s:
        q = select(ShipmentEvent).where(
            ShipmentEvent.conversation_id == uuid.UUID(conversation_id), ShipmentEvent.type == "demo_started"
        )
        return (await s.execute(q)).scalar_one().data


async def test_sandbox_down_falls_back_to_an_unused_ndr_with_the_same_reason(
    demo_client, tms_env, sandbox_down, session_factory
):
    from app.models import Conversation

    before = len(tms_env.fake.ndrs)
    r = await demo_client.post("/api/demo/start", json={"reason_code": "ADDRESS_ISSUE", "language": "hi"})
    assert r.status_code == 200, r.text
    assert len(tms_env.fake.ndrs) == before  # nothing created: an existing NDR was reused
    async with session_factory() as s:
        conv = await s.get(Conversation, __import__("uuid").UUID(r.json()["conversation_id"]))
    assert conv.reason_code == "ADDRESS_ISSUE" and conv.created_via == "demo"
    chat = (await demo_client.get(f"/api/chat/{r.json()['chat_url'].split('/')[-1]}")).json()
    assert chat["language"] == "hi" and re.search(r"[\u0900-\u097F]", chat["messages"][0]["text"])  # Devanagari
    assert (await _demo_event(session_factory, r.json()["conversation_id"]))["fallback"] is True


async def test_fallback_never_reuses_an_ndr_we_already_know(
    demo_client, tms_env, sandbox_down, tenant, session_factory
):
    from app.ingestion.service import ingest_ndr
    from app.models import ReceivedVia
    from tests.conftest import ndr_from

    # Every open NDR with this reason is already ours (a real customer conversation exists).
    for row in tms_env.fake.ndrs:
        if row["reason_code"] == "CUSTOMER_REFUSED":
            async with session_factory() as s:
                await ingest_ndr(s, tenant, ndr_from(row), ReceivedVia.POLL)
    r = await demo_client.post("/api/demo/start", json={"reason_code": "CUSTOMER_REFUSED", "language": "en"})
    assert r.status_code == 503 and "try again" in r.json()["detail"].lower()


async def test_sandbox_path_records_fallback_false(demo_client, session_factory):
    r = await demo_client.post("/api/demo/start", json=BODY)
    assert (await _demo_event(session_factory, r.json()["conversation_id"]))["fallback"] is False


async def test_limits_still_apply_in_fallback(demo_client, rt_settings, sandbox_down):
    rt_settings.demo_per_ip_per_hour = 1
    body = {"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"}
    codes = [(await demo_client.post("/api/demo/start", json=body)).status_code for _ in range(2)]
    assert codes == [200, 429]


async def test_fallback_skips_the_pages_the_poller_already_ingested(
    demo_client, tms_env, sandbox_down, tenant, session_factory
):
    """Live bug: the poller ingests the open list front to back, so pages 1-2 held only known
    NDRs and the demo always said 'busy'. The fallback must look past them."""
    from app.ingestion.service import ingest_ndr
    from app.models import ReceivedVia
    from tests.conftest import ndr_from

    for row in tms_env.fake.ndrs[:100]:  # pages 1-2 fully known
        async with session_factory() as s:
            await ingest_ndr(s, tenant, ndr_from(row), ReceivedVia.POLL)
    reason = next(r["reason_code"] for r in tms_env.fake.ndrs[100:] if r["reason_code"] in demo.DEMO_REASONS)
    r = await demo_client.post("/api/demo/start", json={"reason_code": reason, "language": "en"})
    assert r.status_code == 200, r.text
