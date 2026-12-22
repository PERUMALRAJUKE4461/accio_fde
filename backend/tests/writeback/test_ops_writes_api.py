import httpx
import pytest
from sqlalchemy import update

from app.config import Settings, get_settings
from app.db import get_session_factory
from app.main import create_app
from app.models import ShipmentEvent, TmsWrite
from app.tms.registry import get_tms_factory

from .conftest import ADDRESS, count, enqueue, load, run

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


async def test_auth_required(http):
    for method, path in [
        ("GET", "/api/ops/writes"),
        ("GET", "/api/ops/writes/stats"),
        ("POST", "/api/ops/writes/00000000-0000-0000-0000-000000000000/retry"),
    ]:
        assert (await http.request(method, path)).status_code == 401
        assert (await http.request(method, path, auth=("ops", "wrong"))).status_code == 401


async def test_list_hides_ciphertext_and_full_key(http, session_factory, tenant, conv, tms_env):
    w = await enqueue(session_factory, tenant, conv, "address_update", ADDRESS, tms_env.clock)
    r = await http.get(f"/api/ops/writes?awb={conv.awb}", auth=AUTH)
    [item] = r.json()["writes"]
    assert item["id"] == str(w.id) and item["key_prefix"] == w.idempotency_key[:12]
    assert "payload_enc" not in item and w.idempotency_key not in r.text and w.payload_enc not in r.text
    assert "Flat 302" not in r.text and item["payload"]["pincode"] == "400021"
    assert (await http.get("/api/ops/writes?status=succeeded", auth=AUTH)).json()["writes"] == []


async def test_manual_retry_abandoned_to_pending_and_not_succeeded(http, session_factory, tenant, conv, tms_env):
    w = await enqueue(session_factory, tenant, conv, "address_update", ADDRESS, tms_env.clock)
    async with session_factory() as s, s.begin():
        await s.execute(update(TmsWrite).where(TmsWrite.id == w.id).values(status="abandoned", attempts=8))
    r = await http.post(f"/api/ops/writes/{w.id}/retry", auth=AUTH)
    assert r.status_code == 200 and r.json()["status"] == "pending" and r.json()["attempts"] == 0
    assert (
        await count(
            session_factory,
            ShipmentEvent,
            ShipmentEvent.type == "tms_write_requeued",
            ShipmentEvent.actor == "operator",
        )
        == 1
    )

    await run(session_factory, tms_env, w)
    assert (await load(session_factory, w.id)).status == "succeeded"
    assert (await http.post(f"/api/ops/writes/{w.id}/retry", auth=AUTH)).status_code == 409
    assert (await http.post("/api/ops/writes/00000000-0000-0000-0000-000000000000/retry", auth=AUTH)).status_code == 404


async def test_stats(http, session_factory, tenant, conv, tms_env):
    w = await enqueue(session_factory, tenant, conv, "prepaid", {}, tms_env.clock)
    await run(session_factory, tms_env, w)
    body = (await http.get("/api/ops/writes/stats", auth=AUTH)).json()
    assert body["by_status"]["succeeded"] == 1 and body["by_status"]["pending"] == 0
    assert body["verified_ratio"] == 0.0 and body["mean_attempts"] == 1.0
