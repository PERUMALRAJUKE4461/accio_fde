import asyncio

import httpx
import pytest
from sqlalchemy import text, update

from app.agent import templates as T
from app.models import Conversation
from app.safety.guard import check_outbound
from app.writeback.retry_job import run_outbox_retry

from .rt_helpers import conv_row, events, messages, new_conv, say, start, templates_sent

REATTEMPT_FLOWS = [
    ("en", "Tomorrow evening please", "Yes, correct"),
    ("hinglish", "Kal shaam ko aa jao", "Haan sahi hai"),
    ("hi", "कल शाम को आइए", "हाँ, सही है"),
    ("ta", "நாளை மாலை வாருங்கள்", "ஆம், சரி"),
]


@pytest.mark.parametrize(("lang", "ask", "yes"), REATTEMPT_FLOWS, ids=[f[0] for f in REATTEMPT_FLOWS])
async def test_reattempt_flow_each_language(runtime, tenant, tms_env, lang, ask, yes):
    cid = await new_conv(runtime, tenant, tms_env.fake, 0, lang=lang)
    opening = await start(runtime, cid)
    assert len(opening) == 1
    confirm = await say(runtime, cid, ask)
    assert tms_env.fake.committed_writes() == []  # nothing written before the yes
    done = await say(runtime, cid, yes)
    [write] = tms_env.fake.committed_writes()
    assert write["action"] == "reattempt" and write["payload"]["date"] == "2026-12-22"
    assert write["payload"]["slot"] == "evening"
    assert await templates_sent(runtime.sf, cid) == [
        "opening_not_reachable",
        "confirm_reattempt",
        "done_reattempt",
    ]
    if lang == "ta":
        assert any("\u0b80" <= ch <= "\u0bff" for ch in confirm[0] + done[0])
    if lang == "hi":
        assert any("\u0900" <= ch <= "\u097f" for ch in confirm[0] + done[0])
    types = [e.type for e in await events(runtime.sf, cid)]
    assert types.index("tms_write_succeeded") < len(types) - types[::-1].index("message_out") - 1
    assert (await conv_row(runtime.sf, cid)).state == "RESOLVED"


async def test_address_wrong_then_correct_pincode(runtime, tenant, tms_env):
    cid = await new_conv(runtime, tenant, tms_env.fake, 0, reason="ADDRESS_ISSUE", lang="hinglish")
    await start(runtime, cid)
    await say(runtime, cid, "Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 41102")
    await say(runtime, cid, "Sorry, 411021 hai")
    await say(runtime, cid, "Haan sahi hai")
    [write] = tms_env.fake.committed_writes()
    assert write["action"] == "address"
    assert {k: write["payload"][k] for k in ("line1", "landmark", "pincode")} == {
        "line1": "Flat 302, Shanti Apartments, Sector 21",
        "landmark": "SBI ATM",
        "pincode": "411021",
    }
    assert not any("41102" in str(r.url) and "411021" not in str(r.url) for r in tms_env.fake.requests)
    assert (await templates_sent(runtime.sf, cid))[1:] == ["pincode_invalid_format", "confirm_address", "done_address"]


@pytest.mark.parametrize(
    ("reason", "turns", "path"),
    [
        ("COD_NOT_READY", ["UPI link bhej do", "Haan"], "payment-mode"),
        ("CUSTOMER_REFUSED", ["Nahi chahiye ab, wapas le jao", "Haan sahi hai"], "rto"),
        ("CUSTOMER_NOT_REACHABLE", ["STOP"], "opt-out"),
    ],
)
async def test_prepaid_rto_stop(runtime, tenant, tms_env, reason, turns, path):
    cid = await new_conv(runtime, tenant, tms_env.fake, 0, reason=reason)
    await start(runtime, cid)
    for t in turns:
        last = await say(runtime, cid, t)
    assert [w["action"] for w in tms_env.fake.committed_writes()] == [path]
    assert len(last) == 1
    if path == "opt-out":
        assert await say(runtime, cid, "hello?") == []  # never message again
        assert (await conv_row(runtime.sf, cid)).opted_out


@pytest.mark.parametrize(
    ("text", "template"),
    [
        ("You people are useless idiots, stop wasting my time", "abuse_close"),
        ("Discount do toh le lunga", "no_promise"),
        ("What is the cricket score today?", "redirect"),
    ],
)
async def test_no_write_intents(runtime, tenant, tms_env, text, template):
    cid = await new_conv(runtime, tenant, tms_env.fake, 0)
    await start(runtime, cid)
    replies = await say(runtime, cid, text)
    assert tms_env.fake.committed_writes() == []
    assert (await templates_sent(runtime.sf, cid))[-1] == template and len(replies) == 1


async def test_pii_never_stored_in_clear(runtime, tenant, tms_env):
    cid = await new_conv(runtime, tenant, tms_env.fake, 0, reason="ADDRESS_ISSUE")
    await start(runtime, cid)
    await say(runtime, cid, "The address is wrong. It is Flat 302, Shanti Apartments, near SBI ATM, pincode 411021")
    await say(runtime, cid, "also my number is 9876543210")
    async with runtime.sf() as s:
        msgs = " ".join((await s.execute(text("SELECT (to_jsonb(m) - 'text_enc')::text FROM messages m"))).scalars())
        evs = " ".join((await s.execute(text("SELECT data::text FROM shipment_events"))).scalars())
        convs = " ".join(
            (await s.execute(text("SELECT (to_jsonb(c) - 'collected_enc')::text FROM conversations c"))).scalars()
        )
    for secret in ("Shanti", "SBI ATM", "9876543210"):
        assert secret not in msgs and secret not in evs and secret not in convs, secret
    assert "411021" not in msgs and "411021" not in evs  # the console's collected copy keeps the pincode only
    inbound = [m for m in await messages(runtime.sf, cid) if m.direction == "in"]
    assert inbound[0].text_masked == "The address is wrong. It is [ADDRESS], near [ADDRESS], pincode [PIN]"
    assert inbound[1].text_masked == "also my number is [PHONE]"


async def test_ambiguous_write_then_retry_job_posts_final_message(runtime, tenant, tms_env):
    fake = tms_env.fake
    cid = await new_conv(runtime, tenant, fake, 0)
    await start(runtime, cid)
    await say(runtime, cid, "Tomorrow evening please")

    real_get = fake._handle_get
    fake.lose_response_rate = 1.0  # the write commits, every response is lost…
    fake._handle_get = lambda req, path: (  # …and the shipment can't be read to verify
        httpx.Response(500, json={"error": {"code": "INTERNAL"}})
        if path.startswith("/v1/shipments")
        else real_get(req, path)
    )
    replies = await say(runtime, cid, "Yes")
    assert replies == [T.render("write_pending", "en", {})]
    assert fake.reattempt_count(fake.ndrs[0]["awb"]) == 1

    fake.lose_response_rate, fake._handle_get = 0.0, real_get
    tms_env.clock.advance(31)
    await run_outbox_retry(runtime.sf, runtime.tms, clock=tms_env.clock)
    assert fake.reattempt_count(fake.ndrs[0]["awb"]) == 1  # resent with the same key: replayed
    assert (await templates_sent(runtime.sf, cid))[-1] == "done_reattempt"  # via the settlement callback
    assert (await conv_row(runtime.sf, cid)).state == "RESOLVED"


async def test_concurrent_messages_are_serialised(runtime, tenant, tms_env):
    cid = await new_conv(runtime, tenant, tms_env.fake, 0)
    await start(runtime, cid)
    await say(runtime, cid, "Tomorrow evening please")
    a, b = await asyncio.gather(say(runtime, cid, "Yes"), say(runtime, cid, "Yes"))
    assert len(tms_env.fake.committed_writes()) == 1
    sent = await templates_sent(runtime.sf, cid)
    assert sent[-2:] == ["done_reattempt", "already_resolved"]  # one after the other, never interleaved
    assert (await conv_row(runtime.sf, cid)).state == "RESOLVED"


async def test_human_mode_stores_but_stays_quiet(runtime, tenant, tms_env):
    cid = await new_conv(runtime, tenant, tms_env.fake, 0)
    await start(runtime, cid)
    async with runtime.sf() as s, s.begin():
        await s.execute(update(Conversation).where(Conversation.id == cid).values(mode="human"))
    assert await say(runtime, cid, "hello, kal shaam") == []
    assert [m.direction for m in await messages(runtime.sf, cid)] == ["out", "in"]


async def test_phone_opted_out_elsewhere_silences_other_conversation(runtime, tenant, tms_env):
    fake = tms_env.fake
    fake.ndrs[1]["customer"]["phone"] = fake.ndrs[0]["customer"]["phone"]  # same customer, two shipments
    a = await new_conv(runtime, tenant, fake, 0)
    b = await new_conv(runtime, tenant, fake, 1)
    await start(runtime, a)
    await start(runtime, b)
    await say(runtime, a, "STOP")
    assert await say(runtime, b, "kal shaam aana") == []
    assert (await conv_row(runtime.sf, b)).state == "SUPPRESSED"


async def test_guard_failure_sends_fallback(runtime, tenant, tms_env, monkeypatch):
    monkeypatch.setitem(T.TEMPLATES["confirm_reattempt"], "en", "Free delivery on {date} {slot}?")
    cid = await new_conv(runtime, tenant, tms_env.fake, 0)
    await start(runtime, cid)
    replies = await say(runtime, cid, "Tomorrow evening please")
    assert replies == [T.render("handoff_ops", "en", {})] and check_outbound(replies[0]).ok
    evs = await events(runtime.sf, cid)
    [guard] = [e for e in evs if e.type == "guard_triggered"]
    assert guard.data["template"] == "confirm_reattempt" and guard.data["reasons"][0].startswith("promise_word")
