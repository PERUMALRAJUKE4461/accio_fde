"""Conversation view: decrypted for ops, contact masked until an audited reveal, merged timeline."""

from datetime import date

from sqlalchemy import select

from app.models import ShipmentEvent
from tests.console.helpers import opened, ops_get, ops_post, say


async def test_detail_decrypts_messages_and_masks_contact(app_client, runtime, tenant, tms_env):
    cid = await opened(runtime, tenant, tms_env, 2, reason="ADDRESS_ISSUE")
    said = "New address: Flat 9, Lake View Apartments, near City Mall, pincode 560038"
    await say(runtime, cid, said)
    d = (await ops_get(app_client, f"/api/ops/conversations/{cid}")).json()

    assert said in [m["text"] for m in d["messages"] if m["sender"] == "customer"]
    agent = [m for m in d["messages"] if m["sender"] == "agent"]
    assert agent and all(m["template_id"] for m in agent)
    assert d["collected"]["pincode"] == "560038" and "Lake View" in (d["collected"]["line1"] or "")

    ndr = tms_env.fake.ndrs[2]
    phone, name = ndr["customer"]["phone"], ndr["customer"]["name"]
    assert d["ndr"]["phone"] == "******" + phone[-4:] and phone not in str(d)
    assert d["ndr"]["customer_name"] == name[0] + "." and name not in str(d)
    assert d["ndr"]["address_line1"] == "[REDACTED]"
    assert d["chat_url"].startswith("/chat/") and set(d["allowed_actions"]) >= {"reattempt", "rto"}


async def test_reveal_contact_is_audited_with_operator(app_client, runtime, tenant, tms_env, session_factory):
    cid = await opened(runtime, tenant, tms_env, 0)
    r = await ops_post(app_client, f"/api/ops/conversations/{cid}/reveal-contact", operator="Asha K")
    ndr = tms_env.fake.ndrs[0]
    assert r.json() == {"name": ndr["customer"]["name"], "phone": ndr["customer"]["phone"]}
    async with session_factory() as s:
        ev = (
            await s.execute(
                select(ShipmentEvent).where(ShipmentEvent.conversation_id == cid, ShipmentEvent.type == "pii_revealed")
            )
        ).scalar_one()
    assert ev.actor == "operator" and ev.data == {"operator": "Asha K"}


async def test_timeline_merges_local_and_tms(app_client, runtime, tenant, tms_env):
    cid = await opened(runtime, tenant, tms_env, 0)
    d = (await ops_get(app_client, f"/api/ops/conversations/{cid}")).json()
    assert d["tms_timeline_available"] is True
    sources = {e["source"] for e in d["timeline"]}
    assert sources == {"local", "tms"}
    ats = [e["at"] for e in d["timeline"]]
    assert ats == sorted(ats, key=lambda a: a.replace("Z", "+00:00"))


async def test_timeline_survives_tms_outage(app_client, runtime, tenant, tms_env):
    cid = await opened(runtime, tenant, tms_env, 0)
    tms_env.fake.fail_before_commit_rate = 1.0  # every TMS call now 5xx
    d = (await ops_get(app_client, f"/api/ops/conversations/{cid}")).json()
    assert d["tms_timeline_available"] is False and d["timeline"]


async def test_valid_reattempt_dates_skip_sunday_on_friday(app_client, runtime, tenant, tms_env):
    tms_env.clock.set_today_ist(date(2026, 12, 25))  # Friday
    cid = await opened(runtime, tenant, tms_env, 0)
    d = (await ops_get(app_client, f"/api/ops/conversations/{cid}")).json()
    assert d["valid_reattempt_dates"] == [
        {"date": "2026-12-25", "weekday": "Friday"},
        {"date": "2026-12-26", "weekday": "Saturday"},
        {"date": "2026-12-28", "weekday": "Monday"},
    ]
