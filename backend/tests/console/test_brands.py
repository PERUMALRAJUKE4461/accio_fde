"""Brand settings editing (G2): validation, audit, and that the agent uses the change at once."""

from sqlalchemy import select

from app.models import BrandConfig, BrandConfigChange
from tests.agent.rt_helpers import templates_sent
from tests.console.helpers import AUTH, opened, ops_get

GOOD = {
    "tone": "formal",
    "allowed_actions": ["reattempt", "rto", "opt_out"],
    "languages": ["hi", "en"],
    "reminder_minutes": 45,
    "ops_contact": "Dellivery desk +91 98100 00000",
}


async def _brand(session_factory, name="TestBrand", **kw):
    async with session_factory() as s, s.begin():
        s.add(
            BrandConfig(
                brand=name,
                allowed_actions=kw.get("allowed_actions", ["reattempt", "address_update", "prepaid", "rto", "opt_out"]),
                languages=kw.get("languages", ["en", "hinglish", "hi", "ta"]),
                ops_contact="Dellivery NDR desk (in-app chat)",
            )
        )


async def _put(client, brand, body, operator="Asha"):
    return await client.put(f"/api/ops/brands/{brand}", json=body, auth=AUTH, headers={"X-Operator-Name": operator})


async def test_list_needs_ops_auth_and_shows_the_options(app_client, session_factory):
    await _brand(session_factory)
    assert (await app_client.get("/api/ops/brands")).status_code == 401
    d = (await ops_get(app_client, "/api/ops/brands")).json()
    assert "TestBrand" in [b["brand"] for b in d["brands"]]
    assert set(d["all_actions"]) == {"reattempt", "address_update", "prepaid", "rto", "opt_out"}
    assert set(d["all_languages"]) == {"en", "hi", "hinglish", "ta"}


async def test_put_updates_and_audits_who_changed_what(app_client, session_factory):
    await _brand(session_factory)
    r = await _put(app_client, "TestBrand", GOOD, operator="Ravi")
    assert r.status_code == 200, r.text
    assert r.json()["changed"] == ["allowed_actions", "languages", "ops_contact", "reminder_minutes", "tone"]
    async with session_factory() as s:
        row = (await s.execute(select(BrandConfig).where(BrandConfig.brand == "TestBrand"))).scalar_one()
        audit = (await s.execute(select(BrandConfigChange))).scalars().all()
    assert (row.tone, row.languages, row.reminder_minutes) == ("formal", ["hi", "en"], 45)
    assert len(audit) == 1 and audit[0].operator == "Ravi"
    assert audit[0].changes["tone"] == ["friendly", "formal"]
    # Saving the same values again changes nothing and writes no audit row.
    assert (await _put(app_client, "TestBrand", GOOD)).json()["changed"] == []
    changes = (await ops_get(app_client, "/api/ops/brands/TestBrand/changes")).json()["changes"]
    assert len(changes) == 1


async def test_put_validation(app_client, session_factory):
    await _brand(session_factory)
    bad = [
        {**GOOD, "allowed_actions": []},
        {**GOOD, "allowed_actions": ["reattempt"]},  # opt_out can't be disabled
        {**GOOD, "allowed_actions": ["teleport", "opt_out"]},
        {**GOOD, "languages": []},
        {**GOOD, "languages": ["fr"]},
        {**GOOD, "reminder_minutes": 4},
        {**GOOD, "reminder_minutes": 1441},
        {**GOOD, "tone": "sarcastic"},
        {**GOOD, "ops_contact": "call 12345"},  # digits that aren't a phone
        {**GOOD, "ops_contact": "visit https://x.example"},
        {**GOOD, "ops_contact": "free refund desk"},  # promise words
    ]
    for body in bad:
        assert (await _put(app_client, "TestBrand", body)).status_code == 422, body
    assert (await _put(app_client, "NoSuchBrand", GOOD)).status_code == 404


async def test_a_tone_change_applies_to_the_next_opening(app_client, runtime, tenant, tms_env, session_factory):
    brand = tms_env.fake.ndrs[0]["brand"]
    await _brand(session_factory, name=brand)
    assert (await _put(app_client, brand, {**GOOD, "languages": ["en"]})).status_code == 200
    cid = await opened(runtime, tenant, tms_env, 0)
    async with session_factory() as s:
        from app.crypto import decrypt_str
        from app.models import Message

        first = (
            (await s.execute(select(Message).where(Message.conversation_id == cid).order_by(Message.seq)))
            .scalars()
            .first()
        )
    assert decrypt_str(first.text_enc).startswith("Good day.")
    assert (await templates_sent(runtime.sf, cid))[0].startswith("opening_")
