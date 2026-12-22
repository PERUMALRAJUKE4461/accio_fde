import httpx
import pytest
from sqlalchemy import text

from app.config import Settings, get_settings
from app.db import get_session_factory
from app.main import create_app
from app.tms.registry import get_tms_factory

AUTH = ("ops", "s3cret")


@pytest.fixture
async def http(session_factory, tms_env):
    settings = Settings(ops_password="s3cret")
    app = create_app(settings)
    app.dependency_overrides[get_session_factory] = lambda: session_factory
    app.dependency_overrides[get_tms_factory] = lambda: tms_env.factory
    app.dependency_overrides[get_settings] = lambda: settings
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as c:
        yield c


async def test_auth_required(http, tenant):
    routes = [
        ("POST", "/api/ops/tenants"),
        ("POST", f"/api/ops/tenants/{tenant.id}/register-webhook"),
        ("POST", f"/api/ops/tenants/{tenant.id}/poll-now"),
        ("GET", "/api/ops/scheduler"),
        ("GET", f"/api/shipments/X/timeline?tenant_id={tenant.id}"),
    ]
    for method, path in routes:
        assert (await http.request(method, path)).status_code == 401, path
        assert (await http.request(method, path, auth=("ops", "wrong"))).status_code == 401, path
    assert (await http.get("/api/ops/scheduler", auth=AUTH)).status_code == 200


async def test_create_tenant_stores_only_hash_and_ciphertext(http, session_factory):
    raw = "sk_sandbox_SUPERSECRET_9999"
    r = await http.post("/api/ops/tenants", json={"name": "t1", "api_key": raw}, auth=AUTH)
    assert r.status_code == 200 and r.json()["key_suffix"] == "9999" and raw not in r.text
    async with session_factory() as s:
        dump = " ".join(row[0] for row in await s.execute(text("SELECT t::text FROM tenants t")))
    assert raw not in dump


async def test_create_sandbox_tenant_when_no_key(http):
    r = await http.post("/api/ops/tenants", json={"name": "auto"}, auth=AUTH)
    assert r.status_code == 200 and r.json()["created"] is True


async def test_poll_now_and_timeline(http, tenant, session_factory):
    r = await http.post(f"/api/ops/tenants/{tenant.id}/poll-now", auth=AUTH)
    assert r.status_code == 200 and r.json()["created"] > 0
    r = await http.get(f"/api/shipments/DLVFAKE100000/timeline?tenant_id={tenant.id}", auth=AUTH)
    body = r.json()
    assert r.status_code == 200 and [e["type"] for e in body["events"]][:2] == ["ndr_received", "conversation_created"]
    assert body["tms_timeline_available"] is True
    assert (await http.get(f"/api/shipments/NOPE/timeline?tenant_id={tenant.id}", auth=AUTH)).status_code == 404


async def test_register_webhook(http, tenant):
    r = await http.post(f"/api/ops/tenants/{tenant.id}/register-webhook", auth=AUTH)
    assert r.status_code == 200 and tenant.webhook_token not in r.text
