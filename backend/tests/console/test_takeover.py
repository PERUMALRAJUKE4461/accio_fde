"""Human takeover: the agent goes quiet, the operator talks (through the guard), then hands back."""

from sqlalchemy import select

from app.models import BrandConfig, Message, ShipmentEvent
from tests.agent.rt_helpers import conv_row, templates_sent
from tests.console.helpers import opened, ops_get, ops_post


async def _chat(app_client, runtime, cid, text):
    tok = (await conv_row(runtime.sf, cid)).chat_token
    return await app_client.post(f"/api/chat/{tok}/messages", json={"text": text})


async def test_takeover_silences_agent_and_notice_is_sent_once(app_client, runtime, tenant, tms_env):
    cid = await opened(runtime, tenant, tms_env, 0)
    for _ in range(2):  # idempotent
        r = await ops_post(app_client, f"/api/ops/conversations/{cid}/takeover", operator="Ravi")
        assert r.status_code == 200 and r.json()["mode"] == "human"
    assert (await templates_sent(runtime.sf, cid)).count("human_takeover_notice") == 1

    r = await _chat(app_client, runtime, cid, "kal shaam")
    assert r.status_code == 200 and r.json()["messages"] == []  # stored, not answered
    d = (await ops_get(app_client, f"/api/ops/conversations/{cid}")).json()
    assert d["messages"][-1]["sender"] == "customer" and d["messages"][-1]["text"] == "kal shaam"
    takeovers = [e for e in d["timeline"] if e["type"] == "human_takeover"]
    assert len(takeovers) == 1 and takeovers[0]["actor"] == "operator" and takeovers[0]["data"]["operator"] == "Ravi"


async def test_operator_message_rules(app_client, runtime, tenant, tms_env, session_factory):
    cid = await opened(runtime, tenant, tms_env, 0)
    url = f"/api/ops/conversations/{cid}/messages"
    assert (await ops_post(app_client, url, {"text": "Hello"})).status_code == 409  # agent mode

    await ops_post(app_client, f"/api/ops/conversations/{cid}/takeover")
    before = len((await ops_get(app_client, f"/api/ops/conversations/{cid}")).json()["messages"])
    r = await ops_post(app_client, url, {"text": "Sorry! I'll give you 10% discount on this order"}, operator="Asha")
    assert r.status_code == 422 and r.json()["reasons"]
    async with session_factory() as s:
        n_msgs = len((await s.execute(select(Message).where(Message.conversation_id == cid))).scalars().all())
        guard = (
            await s.execute(
                select(ShipmentEvent).where(
                    ShipmentEvent.conversation_id == cid, ShipmentEvent.type == "guard_triggered"
                )
            )
        ).scalar_one()
    assert n_msgs == before  # nothing persisted except the audit event
    assert guard.actor == "operator" and guard.data["operator"] == "Asha"

    r = await ops_post(app_client, url, {"text": "Your parcel will come tomorrow evening."}, operator="Asha")
    assert r.status_code == 200 and r.json()["message"]["author"] == "Asha"
    tok = (await conv_row(runtime.sf, cid)).chat_token
    chat = (await app_client.get(f"/api/chat/{tok}")).json()["messages"]
    assert chat[-1] == {**chat[-1], "sender": "operator", "text": "Your parcel will come tomorrow evening."}


async def test_operator_may_share_the_brands_ops_contact(app_client, runtime, tenant, tms_env, session_factory):
    async with session_factory() as s, s.begin():
        s.add(
            BrandConfig(
                brand=tms_env.fake.ndrs[0]["brand"],
                allowed_actions=["reattempt", "address_update", "prepaid", "rto", "opt_out"],
                languages=["en"],
                ops_contact="+91 98100 00000",
            )
        )
    cid = await opened(runtime, tenant, tms_env, 0)
    await ops_post(app_client, f"/api/ops/conversations/{cid}/takeover")
    url = f"/api/ops/conversations/{cid}/messages"
    assert (await ops_post(app_client, url, {"text": "Call us on +91 98100 00000"})).status_code == 200
    assert (await ops_post(app_client, url, {"text": "Call me on 9123456789"})).status_code == 422


async def test_opted_out_conversation_refuses_operator_messages(app_client, runtime, tenant, tms_env):
    cid = await opened(runtime, tenant, tms_env, 0)
    await _chat(app_client, runtime, cid, "STOP")
    await ops_post(app_client, f"/api/ops/conversations/{cid}/takeover")
    r = await ops_post(app_client, f"/api/ops/conversations/{cid}/messages", {"text": "Hello?"})
    assert r.status_code == 409


async def test_handback_resumes_agent_on_next_message(app_client, runtime, tenant, tms_env):
    cid = await opened(runtime, tenant, tms_env, 0)
    await ops_post(app_client, f"/api/ops/conversations/{cid}/takeover")
    n = len(await templates_sent(runtime.sf, cid))
    r = await ops_post(app_client, f"/api/ops/conversations/{cid}/handback", operator="Ravi")
    assert r.json()["mode"] == "agent"
    assert len(await templates_sent(runtime.sf, cid)) == n  # no automatic message on handback
    r = await _chat(app_client, runtime, cid, "kal shaam")
    assert r.json()["messages"]  # the agent answers again
