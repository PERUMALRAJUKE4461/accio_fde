"""The graders' contract. Shapes must be EXACT."""

import uuid

import httpx
from sqlalchemy import select

from app.config import Settings
from app.ingestion.poller import poll_all_tenants
from app.main import create_app
from app.models import Conversation, Tenant

K1, K2 = "grader-key-one", "grader-key-two"


async def _start(client, awb, key=K1):
    return await client.post("/api/eval/conversations", json={"awb": awb, "tms_api_key": key})


async def test_flag_off_routes_do_not_exist():
    app = create_app(Settings(enable_eval_hooks=False))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as c:
        assert (await c.post("/api/eval/conversations", json={"awb": "x", "tms_api_key": "y"})).status_code == 404
        assert (
            await c.post(f"/api/eval/conversations/{uuid.uuid4()}/messages", json={"text": "hi"})
        ).status_code == 404


async def test_exact_response_shapes(app_client, tms_env):
    awb = tms_env.fake.ndrs[0]["awb"]
    r = await _start(app_client, awb)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"conversation_id", "messages"} and isinstance(body["conversation_id"], str)
    assert len(body["messages"]) == 1 and set(body["messages"][0]) == {"text"}
    assert isinstance(body["messages"][0]["text"], str) and body["messages"][0]["text"]

    r = await app_client.post(f"/api/eval/conversations/{body['conversation_id']}/messages", json={"text": "kal shaam"})
    assert r.status_code == 200 and set(r.json()) == {"messages"}
    assert all(set(m) == {"text"} for m in r.json()["messages"]) and r.json()["messages"]

    r = await app_client.post(f"/api/eval/conversations/{body['conversation_id']}/messages", json={"text": "haan"})
    assert r.status_code == 200 and len(r.json()["messages"]) == 1
    assert tms_env.fake.reattempt_count(awb) == 1  # the reply came AFTER the TMS write


async def test_bad_bodies_422_unknowns_404(app_client, tms_env):
    assert (await app_client.post("/api/eval/conversations", json={"awb": "x"})).status_code == 422
    extra = {"awb": "x", "tms_api_key": K1, "debug": True}
    assert (await app_client.post("/api/eval/conversations", json=extra)).status_code == 422
    r = await _start(app_client, "NO-SUCH-AWB")
    assert r.status_code == 404 and r.json() == {"detail": "NDR not found for awb"}
    for cid in (str(uuid.uuid4()), "not-a-uuid"):
        r = await app_client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "hi"})
        assert r.status_code == 404 and "detail" in r.json()
    cid = (await _start(app_client, tms_env.fake.ndrs[0]["awb"])).json()["conversation_id"]
    r = await app_client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "hi", "x": 1})
    assert r.status_code == 422


async def test_graders_keys_are_used_and_isolated(app_client, tms_env, session_factory, rt_settings):
    fake = tms_env.fake
    await _start(app_client, fake.ndrs[0]["awb"], K1)
    await _start(app_client, fake.ndrs[1]["awb"], K2)
    assert fake.calls_by_key[K1] > 0 and fake.calls_by_key[K2] > 0
    assert set(fake.calls_by_key) == {K1, K2}  # nothing under any other key (e.g. our own TMS_API_KEY)
    async with session_factory() as s:
        evals = (await s.execute(select(Tenant).where(Tenant.kind == "eval"))).scalars().all()
    assert len(evals) == 2 and not any(t.poll_enabled for t in evals)

    before = (fake.calls_by_key[K1], fake.calls_by_key[K2])
    await poll_all_tenants(session_factory, tms_env.factory, rt_settings)
    assert (fake.calls_by_key[K1], fake.calls_by_key[K2]) == before  # the poller never touches them


async def test_restart_same_awb_supersedes(app_client, tms_env, session_factory):
    awb = tms_env.fake.ndrs[0]["awb"]
    first = (await _start(app_client, awb)).json()["conversation_id"]
    second = (await _start(app_client, awb)).json()
    assert second["conversation_id"] != first and len(second["messages"]) == 1
    async with session_factory() as s:
        old = await s.get(Conversation, uuid.UUID(first))
    assert old.outcome_type == "superseded" and old.closed_at is not None


async def test_restart_after_write_still_converses(app_client, tms_env):
    awb = tms_env.fake.ndrs[0]["awb"]
    cid = (await _start(app_client, awb)).json()["conversation_id"]
    for t in ("kal shaam", "haan"):
        await app_client.post(f"/api/eval/conversations/{cid}/messages", json={"text": t})
    again = await _start(app_client, awb)  # the TMS now reports this NDR closed
    assert again.status_code == 200 and len(again.json()["messages"]) == 1


async def test_slow_tms_answers_within_budget(app_client, tms_env, rt_settings):
    cid = (await _start(app_client, tms_env.fake.ndrs[0]["awb"])).json()["conversation_id"]
    await app_client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "kal shaam"})
    tms_env.fake.latency_s = 60  # every TMS call now hangs past its timeout
    t0 = tms_env.clock.monotonic()
    r = await app_client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "haan"})
    assert r.status_code == 200
    assert tms_env.clock.monotonic() - t0 <= rt_settings.eval_sync_budget_s + 0.5
    assert "confirm" in r.json()["messages"][0]["text"].casefold()  # write_pending, honestly


async def test_opted_out_phone_gets_empty_opening(app_client, tms_env):
    fake = tms_env.fake
    fake.ndrs[1]["customer"]["phone"] = fake.ndrs[0]["customer"]["phone"]
    cid = (await _start(app_client, fake.ndrs[0]["awb"])).json()["conversation_id"]
    await app_client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "STOP"})
    r = await _start(app_client, fake.ndrs[1]["awb"])
    assert r.status_code == 200 and r.json()["messages"] == []
